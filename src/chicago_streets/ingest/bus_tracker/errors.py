"""Exceptions for the Bus Tracker API."""

from chicago_streets.errors import ChicagoStreetsError


class BusTrackerError(ChicagoStreetsError):
    """Base class for Bus Tracker failures."""


class MalformedResponse(BusTrackerError):
    """A body that isn't a Bus Tracker response: not JSON, no `bustime-response`, or an error entry with no message."""


class DailyLimitExceeded(BusTrackerError):
    """CTA refused the call: the key's daily transaction limit is used up. Retrying today only spends more."""


class KeyRejected(BusTrackerError):
    """CTA refused the API key: missing, invalid, or not permitted. A configuration error, not transient."""


class RequestRejected(BusTrackerError):
    """CTA answered with a message the client doesn't retry: our request was wrong, or the message is new.

    A new message should be added to the client's classification, not retried blindly.
    """

    def __init__(self, msg: str) -> None:
        super().__init__(f"bus tracker: {msg}")
        self.msg = msg


class BusTrackerUnavailable(BusTrackerError):
    """No requested route succeeded within the attempts and the deadline.

    Carries the raw bodies received, if any, so they can still be stored. Never the URL, which holds the key.
    """

    def __init__(self, *, routes: tuple[str, ...], attempts: int, raw: tuple[bytes, ...]) -> None:
        super().__init__(f"routes: no answer for {', '.join(routes)} after {attempts} attempts")
        self.routes = routes
        self.attempts = attempts
        self.raw = raw
