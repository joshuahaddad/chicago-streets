"""Exceptions for the Bus Tracker API.

Every exception that leaves a call is a `CallError`, carrying a `RequestRecord` for every request the
call sent, so the caller can log, store and count them (docs/design/0002-bus-tracker-client.md).
`MalformedResponse` and the client's `Transient` are retried inside a call and never leave it.
"""

from chicago_streets.errors import ChicagoStreetsError
from chicago_streets.ingest.bus_tracker.records import RequestRecord


class BusTrackerError(ChicagoStreetsError):
    """Base class for Bus Tracker failures."""


class MalformedResponse(BusTrackerError):
    """A body that isn't a Bus Tracker response: not JSON, no `bustime-response`, or an error entry with no message."""


class CallError(BusTrackerError):
    """A call stopped: the base of every exception that leaves a call. Carries the call's request records."""

    def __init__(self, message: str, *, records: tuple[RequestRecord, ...]) -> None:
        super().__init__(message)
        self.records = records


class DailyLimitExceeded(CallError):
    """CTA refused the call: the key's daily transaction limit is used up. Retrying today only spends more."""


class KeyRejected(CallError):
    """CTA refused the API key: missing, invalid, or not permitted. A configuration error, not transient."""


class RequestRejected(CallError):
    """CTA refused the request: a message the client doesn't retry, or an HTTP 4xx other than 429.

    Our request was wrong, or the message is new. A new message should be added to the client's
    classification, not retried blindly. The exception's message holds CTA's.
    """


class BusTrackerUnavailable(CallError):
    """No requested route, stop, vehicle or pattern got any answer within the attempts and the deadline.

    No answer means no records that parsed and no empty answer (`retry.answered`). `param` is what the
    call asked by (`rt`, `stpid`, `vid` or `pid`), and `ids` the values asked for. Carries a record for
    every request sent, so they can still be stored. Never the URL, which holds the key.
    """

    def __init__(self, *, param: str, ids: tuple[str, ...], records: tuple[RequestRecord, ...]) -> None:
        super().__init__(f"{param}: no answer for {', '.join(ids)} after {len(records)} attempts", records=records)
        self.param = param
        self.ids = ids
