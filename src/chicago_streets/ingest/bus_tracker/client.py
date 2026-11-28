"""The Bus Tracker client: classifying each attempt, retrying pending routes, and merging the results.

The rules are in docs/design/0002-bus-tracker-client.md. The decisions are plain functions:
`classify` turns one parsed attempt into a result per route, or raises for a message that won't change
on retry. Every message the client knows is in the tables below; any other raises `RequestRejected`,
so a new one is added here rather than retried.
"""

from dataclasses import dataclass
from typing import Literal

from chicago_streets.ingest.bus_tracker.errors import DailyLimitExceeded, KeyRejected, RequestRejected
from chicago_streets.ingest.bus_tracker.parse import Vehicle, VehicleParse

# The messages from the v3 guide's error table (pp.48-49) that the client acts on.
NO_DATA = "No data found for parameter(s)"
SERVER_ERROR = "Internal server error - Unable to complete request at this time"
DAILY_LIMIT = "Transaction limit for current day has been exceeded."
KEY_MESSAGES = frozenset({"Invalid API access key supplied", "No API access key supplied", "No API access permitted"})

Status = Literal["done", "empty", "pending"]


@dataclass(frozen=True, kw_only=True)
class RouteResult:
    """One route after an attempt: done (vehicles came back), empty (No data found), or pending (retry it).

    A pending route keeps the vehicles that did parse, in case no later attempt does better.
    """

    status: Status
    vehicles: tuple[Vehicle, ...]
    dropped: int


def raise_if_final(msg: str) -> None:
    """Raise for a message that a retry won't change. Known retryable or empty messages return."""
    if msg == DAILY_LIMIT:
        raise DailyLimitExceeded(f"bus tracker: {msg}")
    if msg in KEY_MESSAGES:
        raise KeyRejected(f"bus tracker: {msg}")
    if msg not in (NO_DATA, SERVER_ERROR):
        raise RequestRejected(msg)


def classify(attempt: VehicleParse, *, requested: tuple[str, ...]) -> dict[str, RouteResult]:
    """Each requested route's result from one parsed attempt.

    A server error naming no route, or a dropped record whose route can't be read, leaves every route
    pending: we can't tell which one it was about.

    Raises:
        DailyLimitExceeded, KeyRejected, RequestRejected: a message that a retry won't change.
    """
    for error in attempt.errors:
        raise_if_final(error.msg)
    all_pending = None in attempt.dropped_routes or any(e.msg == SERVER_ERROR and e.rt is None for e in attempt.errors)
    failing = {e.rt for e in attempt.errors if e.msg == SERVER_ERROR}
    empty = {e.rt for e in attempt.errors if e.msg == NO_DATA}
    routes = dict.fromkeys(requested) | dict.fromkeys(v.rt for v in attempt.vehicles)
    results: dict[str, RouteResult] = {}
    for rt in routes:
        dropped = attempt.dropped_routes.count(rt)
        vehicles = tuple(v for v in attempt.vehicles if v.rt == rt)
        status: Status
        if all_pending or rt in failing or dropped:
            status = "pending"
        elif rt in empty or not vehicles:
            status = "empty"
        else:
            status = "done"
        results[rt] = RouteResult(status=status, vehicles=vehicles, dropped=dropped)
    return results
