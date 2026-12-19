"""Exceptions for the GTFS schedule."""

from datetime import datetime

from chicago_streets.errors import ChicagoStreetsError


class GtfsFeedError(ChicagoStreetsError):
    """A feed can't be loaded as it is: a file or a value doesn't match what the tables expect. Nothing is loaded."""


class GtfsFetchError(ChicagoStreetsError):
    """CTA's server didn't hand over the feed: a timeout, a transport error or an HTTP error status."""


class GtfsFeedRefused(GtfsFeedError):
    """A fetched feed failed to load and was recorded in `gtfs_feed_refused`, so the fetch skips it from now on.

    `published_at` is the server's Last-Modified (naive UTC). When it is None the refusal can't move
    If-Modified-Since, and the next fetch downloads the feed again.
    """

    def __init__(self, message: str, *, feed_id: str, published_at: datetime | None) -> None:
        super().__init__(message)
        self.feed_id = feed_id
        self.published_at = published_at
