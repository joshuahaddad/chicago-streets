"""Bus Tracker's field conventions: its two time formats, its sentinels, and the ID a record names.

Plain functions on values from CTA's JSON, shared by every record type. `ingest/utils.py` holds the
readers that aren't specific to Bus Tracker.

- `getvehicles` times are Chicago local time with no offset (`to_utc`); `getpredictions` is called
  with `unixTime=true`, so its times are UTC milliseconds sent as strings (`from_unix_ms`).
- `psgld` is unknown as "N/A" in vehicles and blank in predictions (`blank_or_na`).
- A missing `dly` means not delayed (`delayed`).
"""

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo("America/Chicago")
TIMESTAMP_FORMAT = "%Y%m%d %H:%M:%S"  # Every call passes tmres=s.
UNIX_EPOCH = datetime(1970, 1, 1)


def to_utc(local: str, *, polled_at: datetime) -> datetime:
    """A Bus Tracker local timestamp as timezone-naive UTC.

    In the hour that repeats when clocks go back, a local time has two UTC readings. This takes the
    later one that isn't after `polled_at`, since a bus can't report from the future; if both are after
    it, the earlier, which is the closer. A local time skipped when clocks go forward is read with the
    offset from before the jump (standard time), as from a clock that hadn't switched yet.
    """
    naive = datetime.strptime(local, TIMESTAMP_FORMAT)
    # fold=0 is the first reading of a repeated time (and the pre-jump offset for a skipped one); fold=1 the second.
    first, second = (naive.replace(tzinfo=CHICAGO, fold=fold).astimezone(UTC).replace(tzinfo=None) for fold in (0, 1))
    return second if first < second <= polled_at else first


def from_unix_ms(value: str) -> datetime:
    """A Bus Tracker `unixTime` value (milliseconds since the epoch, as a string) as timezone-naive UTC.

    Added as a timedelta, not via float seconds, so the milliseconds are exact.
    """
    return UNIX_EPOCH + timedelta(milliseconds=int(value))


def blank_or_na(value: str) -> str | None:
    """`psgld`: CTA sends "" for predictions and "N/A" for vehicles when the load is unknown."""
    return None if value in ("", "N/A") else value


def delayed(record: dict[str, Any]) -> bool:
    """`dly`: missing means not delayed. Anything but a JSON boolean is malformed, since bool("false") is True."""
    value = record.get("dly", False)
    if not isinstance(value, bool):
        raise ValueError(f"dly: {value!r} is not a boolean")
    return value


def field_id(record: object, field: str) -> str | None:
    """The ID a record names in `field`, as text: `None` for a record that isn't an object, or lacks the field."""
    if not isinstance(record, dict):
        return None
    value = cast(dict[str, Any], record).get(field)
    return None if value is None else str(value)
