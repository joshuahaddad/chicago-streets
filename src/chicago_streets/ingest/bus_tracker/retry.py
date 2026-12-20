"""The retry decisions: what each of CTA's answers means for each ID asked, as plain functions and data.

`classify` turns one parsed attempt into a result per ID, or a `Stop` for a message that won't change
on retry. Every message the client knows is in the tables below; any other stops the call with
`RequestRejected`, so a new one is added here rather than retried. `Stop` names the exception and
`CTABusAPI` raises it, since only the client holds the call's request records. `RetrySettings` bounds
the attempts; `CTABusAPI` runs them.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from chicago_streets.ingest.bus_tracker.errors import DailyLimitExceeded, KeyRejected, RequestRejected
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.response import Parsed

# The messages from the v3 guide's error table (pp.48-49) that the client acts on, as CTA sends them.
NO_DATA = "No data found for parameter"  # The guide prints "parameter(s)"; a recorded response has this.
# Asked by vehicle, for a bus with no prediction to make: in CTA's answers to the predictions poller (#54),
# though not in the guide. Like NO_DATA, it means that ID has nothing.
NO_ARRIVALS = "No arrival times"
EMPTY_MESSAGES = frozenset({NO_DATA, NO_ARRIVALS})
SERVER_ERROR = "Internal server error - Unable to complete request at this time"
DAILY_LIMIT = "Transaction limit for current day has been exceeded."
KEY_MESSAGES = frozenset({"Invalid API access key supplied", "No API access key supplied", "No API access permitted"})


Status = Literal["done", "empty", "pending"]


@dataclass(frozen=True, kw_only=True)
class IdResult[R]:
    """One ID after an attempt: done (records came back), empty (no data, or no arrival times), or pending.

    A pending ID keeps the records that did parse, in case no later attempt does better.
    """

    status: Status
    records: tuple[R, ...]
    dropped: int


@dataclass(frozen=True, kw_only=True)
class Stop:
    """An answer a retry won't change: the call stops, and the client raises `error` with `message`."""

    error: type[DailyLimitExceeded | KeyRejected | RequestRejected]
    message: str


def stop_for(msg: str) -> Stop | None:
    """The stop for a message that a retry won't change, or None for a known retryable or empty message."""
    if msg == DAILY_LIMIT:
        return Stop(error=DailyLimitExceeded, message=msg)
    if msg in KEY_MESSAGES:
        return Stop(error=KeyRejected, message=msg)
    if msg not in EMPTY_MESSAGES and msg != SERVER_ERROR:
        return Stop(error=RequestRejected, message=msg)
    return None


def classify[R](attempt: Parsed[R], *, requested: tuple[str, ...]) -> dict[str, IdResult[R]] | Stop:
    """Each requested ID's result from one parsed attempt, or a `Stop` for a message a retry won't change.

    A server error naming no ID, or a dropped record whose ID can't be read, leaves every ID pending:
    we can't tell which one it was about.
    """
    for error in attempt.errors:
        stop = stop_for(error.msg)
        if stop is not None:
            return stop
    all_pending = None in attempt.dropped_ids or any(e.msg == SERVER_ERROR and e.about is None for e in attempt.errors)
    failing = {e.about for e in attempt.errors if e.msg == SERVER_ERROR}
    empty = {e.about for e in attempt.errors if e.msg in EMPTY_MESSAGES}
    results: dict[str, IdResult[R]] = {}
    for key in dict.fromkeys(requested) | dict.fromkeys(attempt.ids):
        dropped = attempt.dropped_ids.count(key)
        records = tuple(r for r, i in zip(attempt.records, attempt.ids, strict=True) if i == key)
        status: Status
        if all_pending or key in failing or dropped:
            status = "pending"
        elif key in empty or not records:
            status = "empty"
        else:
            status = "done"
        results[key] = IdResult(status=status, records=records, dropped=dropped)
    return results


def answered[R](result: IdResult[R]) -> bool:
    """Whether an ID got any answer: done, empty, or still pending but with records that parsed.

    A route that keeps sending one malformed record still returns its valid ones (design note 0002);
    an ID with neither records nor an empty answer, such as one that only ever met server errors, has none.
    """
    return result.status != "pending" or bool(result.records)


def pending_ids[R](ids: tuple[str, ...], results: Mapping[str, IdResult[R]]) -> tuple[str, ...]:
    """The IDs, in the order asked, that no attempt has asked for yet or whose latest result is pending."""
    return tuple(key for key in ids if key not in results or results[key].status == "pending")


@dataclass(frozen=True, kw_only=True)
class RetrySettings:
    """How long a call may take. The worst case, every attempt timing out, must end before the next poll.

    Args:
        timeout: seconds for one request, cut to the time left before the deadline.
        attempts: requests at most, the first included.
        max_wait: the longest wait between attempts. Waits double from 1 s (1, 2, 4, ...) up to it.
        deadline: seconds for the whole call, under the poll interval. No attempt starts after it.
    """

    timeout: float = 5.0
    attempts: int = 4
    max_wait: float = 4.0
    deadline: float = 25.0


@dataclass(frozen=True, kw_only=True)
class Collected[R]:
    """What the retry loop gathered for one call: a record per request, the parsed records, and each ID's status.

    `request_records` holds one `RequestRecord` for every request sent, a timeout included. `failed` are
    the IDs still pending when attempts ran out; their records that did parse are in `records`.
    """

    request_records: tuple[RequestRecord[R], ...]
    records: tuple[R, ...]
    dropped: int
    empty: tuple[str, ...]
    failed: tuple[str, ...]
