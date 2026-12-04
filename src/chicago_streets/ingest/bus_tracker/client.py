"""The Bus Tracker client: the HTTP calls, and the retry loop every call shares.

The rules are in docs/design/0002-bus-tracker-client.md. Every call asks by one ID parameter, up to 10
IDs at a time: `get_vehicles` by route (`rt`), `get_predictions_by_stop` by stop (`stpid`),
`get_predictions_by_vehicle` by vehicle (`vid`) and `get_patterns` by pattern (`pid`). For predictions
the caller picks whichever needs fewer calls. What
each answer means is decided in `retry.py`; this module only runs the attempts.

`CTABusAPI._collect` runs the attempts with tenacity, the same for every call. Each attempt asks only
for the IDs still pending, and an ID keeps the result of the latest attempt that asked for it. An
attempt returns whether any ID is still pending, and tenacity retries on that result, or on a
`Transient` failure (a timeout, a transport error, an HTTP 5xx or 429) or a malformed body, which leave
every ID asked for pending. The waits double up to `RetrySettings.max_wait`. Attempts stop after
`RetrySettings.attempts`, or when the next wait would pass the deadline; each attempt's timeout is cut
to the time left. Every request sent gets a `RequestRecord` (`records.py`), a timeout included, holding
the records its body parsed into. The call
returns what it has, with those records, listing the IDs still failing with the records of theirs that
did parse, unless no ID got any answer (`retry.answered`), when it raises `BusTrackerUnavailable`.
Every exception that leaves a call is a `CallError` carrying the records. An exception the client
doesn't expect is a bug, and becomes `UnhandledError`, which keeps its type and frames but not its
message.

The URL carries the key, and httpx puts the URL in its exception messages, so httpx's exceptions are
never passed on: retryable ones become a retry, and what is raised is the client's own exception.
"""

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import httpx
from tenacity import (
    RetryCallState,
    RetryError,
    Retrying,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
    wait_exponential,
)

from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.errors import (
    BusTrackerError,
    BusTrackerUnavailable,
    CallError,
    MalformedResponse,
    RequestRejected,
    UnhandledError,
)
from chicago_streets.ingest.bus_tracker.patterns import Pattern, PatternsResult, parse_patterns
from chicago_streets.ingest.bus_tracker.predictions import (
    Prediction,
    PredictionKey,
    PredictionsResult,
    parse_predictions,
)
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.response import Parsed
from chicago_streets.ingest.bus_tracker.retry import (
    Collected,
    IdResult,
    RetrySettings,
    Stop,
    answered,
    classify,
    pending_ids,
)
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle, VehiclesResult, parse_vehicles

BASE_URL = "https://www.ctabustracker.com/bustime/api/v3"
MAX_IDS = 10  # At most 10 rt or vid (getvehicles), stpid or vid (getpredictions), pid (getpatterns): pp.8, 20, 25.
KEY_FILE_VARIABLE = "CTA_BUS_TRACKER_KEY_FILE"
TOO_MANY_REQUESTS = 429  # Retried like a 5xx; any other 4xx means our request was wrong.
COMMON_PARAMS = {"format": "json", "tmres": "s"}  # Sent on every call, after the call's own (p.6, p.8).


class Transient(BusTrackerError):
    """An attempt that failed in a way a retry can change: a timeout, a transport error, an HTTP 5xx or 429.

    It never leaves the client: tenacity retries on it, and when attempts run out `_collect` returns
    what it has or raises `BusTrackerUnavailable`.
    """


def utc_now() -> datetime:
    """Our own clock, timezone-naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def read_key(environ: Mapping[str, str]) -> str:
    """The API key, from the file that `CTA_BUS_TRACKER_KEY_FILE` names.

    Raises:
        ConfigurationError: the variable isn't set. The message names the variable, never a value.
    """
    if KEY_FILE_VARIABLE not in environ:
        raise ConfigurationError(f"{KEY_FILE_VARIABLE}: not set")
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
            BusTrackerUnavailable: no route got any answer within the attempts and the deadline.
            UnhandledError: any other exception, a bug.
        """

        def parse(body: bytes, polled_at: datetime) -> Parsed[Vehicle]:
            return parse_vehicles(body, polled_at=polled_at)

        got = self._collect("getvehicles", param="rt", ids=routes, extra={}, parse=parse)
        return VehiclesResult(
            records=got.request_records,
            vehicles=got.records,
            dropped=got.dropped,
            empty_routes=got.empty,
            failed_routes=got.failed,
        )

    def get_predictions_by_stop(self, stops: tuple[str, ...]) -> PredictionsResult:
        """The predictions at up to 10 stops, retrying the stops that fail.

        Raises:
            ValueError: no stops, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no stop got any answer within the attempts and the deadline.
            UnhandledError: any other exception, a bug.
        """
        return self._get_predictions("stpid", stops)

    def get_predictions_by_vehicle(self, vehicles: tuple[str, ...]) -> PredictionsResult:
        """The predictions for up to 10 vehicles, one for each stop each has still to reach.

        Raises:
            ValueError: no vehicles, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no vehicle got any answer within the attempts and the deadline.
            UnhandledError: any other exception, a bug.
        """
        return self._get_predictions("vid", vehicles)

    def get_patterns(self, pids: tuple[str, ...]) -> PatternsResult:
        """Up to 10 patterns by ID (a vehicle's `pid`), retrying the patterns that fail.

        Raises:
            ValueError: no pattern IDs, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no pattern got any answer within the attempts and the deadline.
            UnhandledError: any other exception, a bug.
        """

        def parse(body: bytes, polled_at: datetime) -> Parsed[Pattern]:
            return parse_patterns(body)

        got = self._collect("getpatterns", param="pid", ids=pids, extra={}, parse=parse)
        return PatternsResult(
            records=got.request_records,
            patterns=got.records,
            dropped=got.dropped,
            empty=got.empty,
            failed=got.failed,
        )

    def _get_predictions(self, by: PredictionKey, ids: tuple[str, ...]) -> PredictionsResult:
        """`getpredictions` asked by `by`. `unixTime=true` makes every time UTC, so no repeated-hour rule applies."""

        def parse(body: bytes, polled_at: datetime) -> Parsed[Prediction]:
            return parse_predictions(body, by=by)

        got = self._collect("getpredictions", param=by, ids=ids, extra={"unixTime": "true"}, parse=parse)
        return PredictionsResult(
            records=got.request_records,
            predictions=got.records,
            dropped=got.dropped,
            empty=got.empty,
            failed=got.failed,
        )

    def _collect[R](
        self,
        call: str,
        *,
        param: str,
        ids: tuple[str, ...],
        extra: Mapping[str, str],
        parse: Callable[[bytes, datetime], Parsed[R]],
    ) -> Collected[R]:
        """Up to 10 IDs from `call`, asked by `param`, retrying the IDs that fail and merging the results.

        Args:
            extra: query parameters this call adds to the ones every call sends.
            parse: one body into records, read against `polled_at`, the request's end time (design note
                0002). Raises MalformedResponse for a body that isn't a response.

        Raises:
            ValueError: no IDs, or more than 10.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change.
            BusTrackerUnavailable: no ID got any answer within the attempts and the deadline.
            UnhandledError: any other exception, a bug.
        """
        if not 0 < len(ids) <= MAX_IDS:
            raise ValueError(f"{param}: {len(ids)} given, 1 to {MAX_IDS} allowed")
        start = self._monotonic()
        settings = self._settings
        request_records: list[RequestRecord[R]] = []
        results: dict[str, IdResult[R]] = {}

        def elapsed() -> float:
            return self._monotonic() - start

        attempts_spent = stop_after_attempt(settings.attempts)

        def stop(state: RetryCallState) -> bool:
            # tenacity's stop_before_delay is the deadline rule, but it reads tenacity's own clock; this reads ours.
            return attempts_spent(state) or elapsed() + state.upcoming_sleep >= settings.deadline

        def attempt() -> bool:
            """One request for the IDs still pending. Returns whether any is pending after it."""
            asked = pending_ids(ids, results)
            request = RequestArgs(call=call, params={param: ",".join(asked), **extra, **COMMON_PARAMS})
            timeout = min(settings.timeout, settings.deadline - elapsed())
            outcome = self._attempt(request, asked=asked, timeout=timeout, parse=parse, records=request_records)
            results.update(outcome)
            return any(r.status == "pending" for r in outcome.values())

        retrying = Retrying(
            retry=retry_if_exception_type((Transient, MalformedResponse)) | retry_if_result(bool),
            wait=wait_exponential(multiplier=1, max=settings.max_wait),
            stop=stop,
            sleep=self._sleep,
        )
        try:
            retrying(attempt)
        except RetryError:
            if not any(answered(r) for r in results.values()):
                # from None: the context would hold httpx's exception, whose message has the URL and the key.
                raise BusTrackerUnavailable(param=param, ids=ids, records=tuple(request_records)) from None
        except CallError:
            raise
        except Exception as err:
            # from None: a foreign exception's message, like httpx's, can hold the URL and the key.
            raise UnhandledError(err, records=tuple(request_records)) from None
        return Collected(
            request_records=tuple(request_records),
            records=tuple(record for r in results.values() for record in r.records),
            dropped=sum(r.dropped for r in results.values()),
            empty=tuple(key for key, r in results.items() if r.status == "empty"),
            failed=pending_ids(ids, results),
        )

    def _attempt[R](
        self,
        request: RequestArgs,
        *,
        asked: tuple[str, ...],
        timeout: float,
        parse: Callable[[bytes, datetime], Parsed[R]],
        records: list[RequestRecord[R]],
    ) -> dict[str, IdResult[R]]:
        """One request: each asked ID's result. Appends the request's record to `records`, whatever happens.

        Raises:
            Transient, MalformedResponse: for tenacity to retry.
            DailyLimitExceeded, KeyRejected, RequestRejected: an answer a retry won't change, with `records`.
            Any other exception, a bug, for `_collect` to wrap in UnhandledError.
        """
        started = self._now()
        response: httpx.Response | None = None
        ended: datetime | None = None
        error: str | None = None
        parsed: Parsed[R] | None = None
        try:
            response = self._fetch(request.call, request.params, timeout=timeout)
            ended = self._now()
            stop = stop_for_status(response.status_code)
            if stop is None:
                parsed = parse(response.content, ended)
                outcome = classify(parsed, requested=asked)
            else:
                outcome = stop
            if isinstance(outcome, Stop):
                error = outcome.error.__name__
        except Exception as err:
            # A foreign exception is a bug: the call stops with UnhandledError, so the record names that.
            error = type(err).__name__ if isinstance(err, BusTrackerError) else UnhandledError.__name__
            raise
        finally:
            records.append(
                RequestRecord(
                    request=request,
                    raw=None if response is None else response.content,  # Kept whatever the status.
                    http_status=None if response is None else response.status_code,
                    error=error,
                    request_start_time=started,
                    request_end_time=self._now() if ended is None else ended,
                    parsed=() if parsed is None else parsed.records,
                )
            )
        if isinstance(outcome, Stop):
            raise outcome.error(f"bus tracker: {outcome.message}", records=tuple(records))
        return outcome

    def _fetch(self, call: str, params: Mapping[str, str], *, timeout: float) -> httpx.Response:
        """One GET, with the key added to `params`. Raises Transient for a timeout or transport error."""
        query = {"key": self._key, **params}
        try:
            return self._http.get(f"{BASE_URL}/{call}", params=query, timeout=timeout)
        except httpx.HTTPError:
            # Never pass httpx's exception on: its message holds the URL, and the URL holds the key.
            raise Transient("request: no response (timeout or transport error)") from None


def stop_for_status(status: int) -> Stop | None:
    """A stop with RequestRejected for an HTTP 4xx other than 429, or None to read the body.

    Raises:
        Transient: an HTTP 5xx or 429, which a retry can change.
    """
    if status >= 500 or status == TOO_MANY_REQUESTS:
        raise Transient(f"HTTP {status}")
    if status >= 400:
        return Stop(error=RequestRejected, message=f"HTTP {status}")
    return None
