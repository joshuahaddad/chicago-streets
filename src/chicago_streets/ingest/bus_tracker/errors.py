"""Exceptions for the Bus Tracker API."""

from chicago_streets.errors import ChicagoStreetsError


class BusTrackerError(ChicagoStreetsError):
    """Base class for Bus Tracker failures."""


class MalformedResponse(BusTrackerError):
    """A body that isn't a Bus Tracker response: not JSON, no `bustime-response`, or an error entry with no message."""
