"""The Bus Tracker client: classifying each attempt, retrying pending IDs, and merging the results.

The rules are in docs/design/0002-bus-tracker-client.md. Every call asks by one ID parameter, up to 10
IDs at a time: `get_vehicles` by route (`rt`), `get_predictions_by_stop` by stop (`stpid`) and
`get_predictions_by_vehicle` by vehicle (`vid`). The caller picks whichever needs fewer calls.

The decisions are plain functions: `classify` turns one parsed attempt into a result per ID, or raises
for a message that won't change on retry. Every message the client knows is in the tables below; any
other raises `RequestRejected`, so a new one is added here rather than retried.

`CTABusAPI._collect` runs the attempts with tenacity, the same for every call. Each attempt asks only
for the IDs still pending, and an ID keeps the result of the latest attempt that asked for it. A
timeout, a transport error, an HTTP 5xx or 429, or a malformed body leaves every ID asked for pending.
Attempts stop at the end of the wait schedule, or when the next wait would pass the deadline; each
attempt's timeout is cut to the time left. The call returns what it has, listing the IDs still
failing, unless no ID succeeded, when it raises `BusTrackerUnavailable`.

The URL carries the key, and httpx puts the URL in its exception messages, so httpx's exceptions are
never passed on: retryable ones become a retry, and what is raised is the client's own exception.
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from tenacity import RetryCallState, RetryError, Retrying, TryAgain, retry_never

from chicago_streets.ingest.bus_tracker.errors import (
    BusTrackerError,
    BusTrackerUnavailable,
    DailyLimitExceeded,
    KeyRejected,
    MalformedResponse,
    RequestRejected,
)
from chicago_streets.ingest.bus_tracker.parse import (
    Parsed,
    Prediction,
    PredictionKey,
    Vehicle,
    parse_predictions,
    parse_vehicles,
)

BASE_URL = "https://www.ctabustracker.com/bustime/api/v3"
MAX_IDS = 10  # getvehicles takes at most 10 rt or vid, getpredictions 10 stpid or vid (guide pp.8, 25).
KEY_FILE_VARIABLE = "CTA_BUS_TRACKER_KEY_FILE"
TOO_MANY_REQUESTS = 429  # Retried like a 5xx; any other 4xx means our request was wrong.

# The messages from the v3 guide's error table (pp.48-49) that the client acts on, as CTA sends them.
NO_DATA = "No data found for parameter"  # The guide prints "parameter(s)"; a recorded response has this.
SERVER_ERROR = "Internal server error - Unable to complete request at this time"
DAILY_LIMIT = "Transaction limit for current day has been exceeded."
KEY_MESSAGES = frozenset({"Invalid API access key supplied", "No API access key supplied", "No API access permitted"})

Status = Literal["done", "empty", "pending"]


@dataclass(frozen=True, kw_only=True)
class IdResult[R]:
    """One ID after an attempt: done (records came back), empty (No data found), or pending (retry it).

    A pending ID keeps the records that did parse, in case no later attempt does better.
    """

    status: Status
    records: tuple[R, ...]
    dropped: int


def raise_if_final(msg: str) -> None:
    """Raise for a message that a retry won't change. Known retryable or empty messages return."""
    if msg == DAILY_LIMIT:
        raise DailyLimitExceeded(f"bus tracker: {msg}")
    if msg in KEY_MESSAGES:
        raise KeyRejected(f"bus tracker: {msg}")
    if msg not in (NO_DATA, SERVER_ERROR):
        raise RequestRejected(msg)


def classify[R](attempt: Parsed[R], *, requested: tuple[str, ...]) -> dict[str, IdResult[R]]:
    """Each requested ID's result from one parsed attempt.

    A server error naming no ID, or a dropped record whose ID can't be read, leaves every ID pending:
    we can't tell which one it was about.

    Raises:
        DailyLimitExceeded, KeyRejected, RequestRejected: a message that a retry won't change.
    """
    for error in attempt.errors:
        raise_if_final(error.msg)
    all_pending = None in attempt.dropped_ids or any(e.msg == SERVER_ERROR and e.about is None for e in attempt.errors)
    failing = {e.about for e in attempt.errors if e.msg == SERVER_ERROR}
    empty = {e.about for e in attempt.errors if e.msg == NO_DATA}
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


def pending_ids[R](ids: tuple[str, ...], results: Mapping[str, IdResult[R]]) -> tuple[str, ...]:
    """The IDs, in the order asked, that no attempt has asked for yet or whose latest result is pending."""
    return tuple(key for key in ids if key not in results or results[key].status == "pending")


@dataclass(frozen=True, kw_only=True)
class RetrySettings:
    """How long a call may take. The worst case, every attempt timing out, must end before the next poll.

    Args:
        timeout: seconds for one request, cut to the time left before the deadline.
        waits: seconds to wait before each attempt; the first is 0, and the length is the number of attempts.
        deadline: seconds for the whole call, under the poll interval.
    """

    timeout: float = 5.0
    waits: tuple[float, ...] = (0.0, 1.0, 2.0, 4.0)
    deadline: float = 25.0


@dataclass(frozen=True, kw_only=True)
class Collected[R]:
    """What the retry loop gathered for one call: the bodies, the records, and each ID's final status.

    `raw` holds every body received, one per attempt that got an answer. `failed` are the IDs still
    pending when attempts ran out; their records that did parse are in `records`.
    """

    raw: tuple[bytes, ...]
    records: tuple[R, ...]
    dropped: int
    empty: tuple[str, ...]
    failed: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class VehiclesResult:
    """What one `get_vehicles` call returns.

    `raw` holds every body received, one per attempt that got an answer. `failed_routes` are the routes
    still pending when attempts ran out; their vehicles that did parse are in `vehicles`.
    """

    raw: tuple[bytes, ...]
    vehicles: tuple[Vehicle, ...]
    dropped: int
    empty_routes: tuple[str, ...]
    failed_routes: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class PredictionsResult:
    """What one `get_predictions_by_stop` or `get_predictions_by_vehicle` call returns.

    `empty` and `failed` are stop IDs or vehicle IDs, whichever the call asked by; otherwise as `VehiclesResult`.
    """

    raw: tuple[bytes, ...]
    predictions: tuple[Prediction, ...]
    dropped: int
    empty: tuple[str, ...]
    failed: tuple[str, ...]


def utc_now() -> datetime:
    """Our own clock, timezone-naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def read_key(environ: Mapping[str, str]) -> str:
    """The API key, from the file that `CTA_BUS_TRACKER_KEY_FILE` names.

    Raises:
        BusTrackerError: the variable isn't set. The message names the variable, never a value.
    """
    if KEY_FILE_VARIABLE not in environ:
        raise BusTrackerError(f"{KEY_FILE_VARIABLE}: not set")
    return Path(environ[KEY_FILE_VARIABLE]).read_text().strip()


class CTABusAPI:
    """Calls to the Bus Tracker v3 API. Takes its `httpx.Client` as an argument, so tests pass a fake transport."""

    def __init__(
        self,
        *,
        http: httpx.Client,
        key: str,
        settings: RetrySettings,
        now: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http
        self._key = key
        self._settings = settings
        self._now = now
        self._monotonic = monotonic
        self._sleep = sleep

    def get_vehicles(self, routes: tuple[str, ...]) -> VehiclesResult:
        """The vehicles on up to 10 routes, retrying the routes that fail.

        Raises:
            ValueError: no routes, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no route succeeded within the attempts and the deadline.
        """

        def parse(body: bytes) -> Parsed[Vehicle]:
            return parse_vehicles(body, polled_at=self._now())

        got = self._collect("getvehicles", param="rt", ids=routes, extra={}, parse=parse)
        return VehiclesResult(
            raw=got.raw, vehicles=got.records, dropped=got.dropped, empty_routes=got.empty, failed_routes=got.failed
        )

    def get_predictions_by_stop(self, stops: tuple[str, ...]) -> PredictionsResult:
        """The predictions at up to 10 stops, retrying the stops that fail.

        Raises:
            ValueError: no stops, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no stop succeeded within the attempts and the deadline.
        """
        return self._get_predictions("stpid", stops)

    def get_predictions_by_vehicle(self, vehicles: tuple[str, ...]) -> PredictionsResult:
        """The predictions for up to 10 vehicles, one for each stop each has still to reach.

        Raises:
            ValueError: no vehicles, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no vehicle succeeded within the attempts and the deadline.
        """
        return self._get_predictions("vid", vehicles)

    def _get_predictions(self, by: PredictionKey, ids: tuple[str, ...]) -> PredictionsResult:
        """`getpredictions` asked by `by`. `unixTime=true` makes every time UTC, so no repeated-hour rule applies."""

        def parse(body: bytes) -> Parsed[Prediction]:
            return parse_predictions(body, by=by)

        got = self._collect("getpredictions", param=by, ids=ids, extra={"unixTime": "true"}, parse=parse)
        return PredictionsResult(
            raw=got.raw, predictions=got.records, dropped=got.dropped, empty=got.empty, failed=got.failed
        )

    def _collect[R](
        self,
        call: str,
        *,
        param: str,
        ids: tuple[str, ...],
        extra: Mapping[str, str],
        parse: Callable[[bytes], Parsed[R]],
    ) -> Collected[R]:
        """Up to 10 IDs from `call`, asked by `param`, retrying the IDs that fail and merging the results.

        Args:
            extra: query parameters this call adds to the ones every call sends.
            parse: one body into records, raising MalformedResponse for a body that isn't a response.

        Raises:
            ValueError: no IDs, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no ID succeeded within the attempts and the deadline.
        """
        if not 0 < len(ids) <= MAX_IDS:
            raise ValueError(f"{param}: {len(ids)} given, 1 to {MAX_IDS} allowed")
        start = self._monotonic()
        waits = self._settings.waits
        raw: list[bytes] = []
        results: dict[str, IdResult[R]] = {}

        def elapsed() -> float:
            return self._monotonic() - start

        def stop(state: RetryCallState) -> bool:
            # Stop after the last attempt, or when the next wait would already pass the deadline.
            n = state.attempt_number
            return n >= len(waits) or elapsed() + waits[n] >= self._settings.deadline

        def wait(state: RetryCallState) -> float:
            # tenacity asks for the wait before it asks whether to stop, so the last attempt has none.
            n = state.attempt_number
            return waits[n] if n < len(waits) else 0.0

        def attempt() -> None:
            asked = pending_ids(ids, results)
            timeout = min(self._settings.timeout, self._settings.deadline - elapsed())
            response = self._fetch(call, {param: ",".join(asked), **extra}, timeout=timeout)
            raw.append(response.content)  # Kept whatever the status, so a 5xx page can be stored too.
            raise_for_status(response.status_code)
            try:
                parsed = parse(response.content)
            except MalformedResponse:
                raise TryAgain from None
            outcome = classify(parsed, requested=asked)
            results.update(outcome)
            if any(r.status == "pending" for r in outcome.values()):
                raise TryAgain

        retrying = Retrying(stop=stop, wait=wait, retry=retry_never, sleep=self._sleep)
        try:
            retrying(attempt)
        except RetryError:
            attempts = retrying.statistics.get("attempt_number", len(waits))
            if not any(r.status in ("done", "empty") for r in results.values()):
                # from None: the context would hold httpx's exception, whose message has the URL and the key.
                raise BusTrackerUnavailable(param=param, ids=ids, attempts=attempts, raw=tuple(raw)) from None
        return Collected(
            raw=tuple(raw),
            records=tuple(record for r in results.values() for record in r.records),
            dropped=sum(r.dropped for r in results.values()),
            empty=tuple(key for key, r in results.items() if r.status == "empty"),
            failed=pending_ids(ids, results),
        )

    def _fetch(self, call: str, params: dict[str, str], *, timeout: float) -> httpx.Response:
        """One GET. Raises TryAgain for a timeout or transport error."""
        query = {"key": self._key, **params, "format": "json", "tmres": "s"}
        try:
            return self._http.get(f"{BASE_URL}/{call}", params=query, timeout=timeout)
        except httpx.HTTPError:
            # Never pass httpx's exception on: its message holds the URL, and the URL holds the key.
            raise TryAgain from None


def raise_for_status(status: int) -> None:
    """Raise TryAgain for an HTTP 5xx or 429, and RequestRejected for any other 4xx."""
    if status >= 500 or status == TOO_MANY_REQUESTS:
        raise TryAgain
    if status >= 400:
        raise RequestRejected(f"HTTP {status}")
