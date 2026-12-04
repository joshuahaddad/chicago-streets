"""What one request to Bus Tracker asked and what came back: a `RequestRecord` for every request sent.

The rules are in docs/design/0002-bus-tracker-client.md ("Each request carries its own record"). A call
sends 1 to 4 requests. Every one gets a record, a timeout included, so the poller can log, store and
count each request whether the call returns or raises. A call's result and every exception that leaves
a call carry its records. This module imports nothing from the package, so `errors.py` can use it.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, kw_only=True)
class RequestArgs:
    """What one request asked: the endpoint, such as `getvehicles`, and its query parameters, never the key."""

    call: str
    params: Mapping[str, str]


@dataclass(frozen=True, kw_only=True)
class RequestRecord:
    """One request sent: what it asked, what came back, and when.

    `raw` and `http_status` are `None` when no response came back (a timeout or a transport error).
    `error` is the class name of the request's error, such as `Transient` or `DailyLimitExceeded`, or
    `None`. `request_end_time` is the `polled_at` the parser reads `tmstmp` against. Times are
    timezone-naive UTC.
    """

    request: RequestArgs
    raw: bytes | None
    http_status: int | None
    error: str | None
    request_start_time: datetime
    request_end_time: datetime
