"""Exceptions for the GTFS schedule."""

from chicago_streets.errors import ChicagoStreetsError


class GtfsFeedError(ChicagoStreetsError):
    """A feed can't be loaded as it is: a file or a value doesn't match what the tables expect. Nothing is loaded."""


class GtfsFetchError(ChicagoStreetsError):
    """CTA's server didn't hand over the feed: a timeout, a transport error or an HTTP error status."""
