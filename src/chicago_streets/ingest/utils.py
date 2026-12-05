"""Reading fields from the records any source in `ingest` parses: decoded JSON, and CSV text.

`text` and `optional_int` take a decoded JSON record and a field name, and raise KeyError or
ValueError when a required field is missing or malformed, so a parser can drop and count the record.

The `parse_` functions take one CSV field as text, as GTFS writes it: an empty field is null, and a
malformed one raises ValueError. `parse_time` reads a GTFS stop time as seconds from the start of the
service day, which can pass 24:00.

`CHICAGO` is the timezone CTA's local times are in, and `utc_now` is our own clock, naive UTC.
"""

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

# The timezone of every local time CTA sends: Bus Tracker's timestamps and GTFS's service days.
CHICAGO = ZoneInfo("America/Chicago")
# GTFS writes a service date as YYYYMMDD.
DATE_FORMAT = "%Y%m%d"


def text(record: dict[str, Any], field: str) -> str:
    """A required field as text. A JSON null is malformed, not the string "None"."""
    value = record[field]
    if value is None:
        raise ValueError(f"{field}: null")
    return str(value)


def optional_int(record: dict[str, Any], field: str) -> int | None:
    """An optional integer field: `None` when absent."""
    return int(record[field]) if field in record else None


def parse_text(value: str) -> str | None:
    """A text field: an empty one is null."""
    return value or None


def parse_int(value: str) -> int | None:
    """An integer field: an empty one is null."""
    return int(value) if value else None


def parse_float(value: str) -> float | None:
    """A decimal field: an empty one is null."""
    return float(value) if value else None


def parse_date(value: str) -> date | None:
    """A service date, written YYYYMMDD: an empty one is null."""
    return datetime.strptime(value, DATE_FORMAT).date() if value else None


def parse_time(value: str) -> int | None:
    """A stop time, written H:MM:SS from the start of the service day, as seconds: an empty one is null.

    The hour can pass 24 (25:30:00 is 91800), so it is not a time of day.

    Raises:
        ValueError: not three numbers separated by colons.
    """
    if not value:
        return None
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def utc_now() -> datetime:
    """Our own clock, timezone-naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)
