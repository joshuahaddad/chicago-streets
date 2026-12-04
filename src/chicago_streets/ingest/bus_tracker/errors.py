"""Exceptions for the Bus Tracker API.

Every exception that leaves a call is a `CallError`, carrying a `RequestRecord` for every request the
call sent, so the caller can log, store and count them (docs/design/0002-bus-tracker-client.md).
`MalformedResponse` and the client's `Transient` are retried inside a call and never leave it.
"""

import traceback
from typing import Any

from chicago_streets.errors import ChicagoStreetsError
from chicago_streets.ingest.bus_tracker.records import RequestRecord


class BusTrackerError(ChicagoStreetsError):
    """Base class for Bus Tracker failures."""


class MalformedResponse(BusTrackerError):
    """A body that isn't a Bus Tracker response: not JSON, no `bustime-response`, or an error entry with no message."""


class CallError(BusTrackerError):
    """A call stopped: the base of every exception that leaves a call. Carries the call's request records.

    The records' `parsed` type is `Any`: an exception is caught by its class, which doesn't say which call
    raised it. The caller knows which call it made.
    """

    def __init__(self, message: str, *, records: tuple[RequestRecord[Any], ...]) -> None:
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

    def __init__(self, *, param: str, ids: tuple[str, ...], records: tuple[RequestRecord[Any], ...]) -> None:
        super().__init__(f"{param}: no answer for {', '.join(ids)} after {len(records)} attempts", records=records)
        self.param = param
        self.ids = ids


class UnhandledError(CallError):
    """An exception the client doesn't expect, such as a `KeyError` from a parser: a bug. The call stops.

    Keeps the original's type name (`original`) and its stack frames (`frames`: file, line, function and
    source line, never values), but not its message: a foreign message, such as httpx's, can hold the
    URL and so the key. The client raises it `from None`, so the original isn't chained. To debug, pass
    the failing record's `raw` and `request_end_time` to the parser locally.
    """

    def __init__(self, original: Exception, *, records: tuple[RequestRecord[Any], ...]) -> None:
        self.original = type(original).__name__
        self.frames = tuple(traceback.format_tb(original.__traceback__))
        super().__init__(f"unhandled {self.original}, its message not kept:\n{''.join(self.frames)}", records=records)
