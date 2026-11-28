"""Bus Tracker JSON into typed records.

Plain functions with no I/O: they take a response body and our own poll time, and return frozen
records. The rules are in docs/design/0002-bus-tracker-client.md:

- Types are converted from the JSON's: `lat`, `lon` and `hdg` arrive as strings.
- A field the schema marks optional is `None` when absent. A documented intentional null
  (`psgld` "N/A", a blank `zone`) is `None`. A missing `dly` means not delayed.
- `tmstmp` is Chicago local time with no offset; it becomes timezone-naive UTC.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse

CHICAGO = ZoneInfo("America/Chicago")
TIMESTAMP_FORMAT = "%Y%m%d %H:%M:%S"  # Every call passes tmres=s.


@dataclass(frozen=True, kw_only=True)
class Vehicle:
    """One vehicle from `getvehicles`. Fields are as in the v3 guide's vehicle schema."""

    vid: str
    tmstmp: datetime
    lat: float
    lon: float
    hdg: int
    pid: int
    rt: str
    des: str
    pdist: int
    dly: bool
    spd: int
    tatripid: str
    tablockid: str
    origtatripno: str
    zone: str | None
    mode: int
    psgld: str | None
    stopid: str | None
    stopstatus: int | None
    timepointid: int | None
    sequence: int | None
    gtfsseq: int | None
    srvtmstmp: datetime | None
    blk: int | None
    stst: int | None
    stsd: date | None


@dataclass(frozen=True, kw_only=True)
class ErrorEntry:
    """One `error` entry in a response. `rt` or `vid` names what it is about; neither means the whole request."""

    msg: str
    rt: str | None
    vid: str | None


@dataclass(frozen=True, kw_only=True)
class VehicleParse:
    """What one `getvehicles` body holds once parsed: the vehicles, how many records were dropped, and the errors.

    The errors are reported as sent. What each one means (empty, retry, raise) is the client's decision.
    """

    vehicles: tuple[Vehicle, ...]
    dropped: int
    errors: tuple[ErrorEntry, ...]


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


def optional_int(record: dict[str, Any], field: str) -> int | None:
    """An optional integer field: `None` when absent."""
    return int(record[field]) if field in record else None


def text(record: dict[str, Any], field: str) -> str:
    """A required field as text. A JSON null is malformed, not the string "None"."""
    value = record[field]
    if value is None:
        raise ValueError(f"{field}: null")
    return str(value)


def delayed(record: dict[str, Any]) -> bool:
    """`dly`: missing means not delayed. Anything but a JSON boolean is malformed, since bool("false") is True."""
    value = record.get("dly", False)
    if not isinstance(value, bool):
        raise ValueError(f"dly: {value!r} is not a boolean")
    return value


def parse_vehicle(record: dict[str, Any], *, polled_at: datetime) -> Vehicle:
    """One vehicle record.

    Raises:
        KeyError, ValueError or TypeError: a required field is missing or malformed.
    """
    psgld = text(record, "psgld")
    return Vehicle(
        vid=text(record, "vid"),
        tmstmp=to_utc(record["tmstmp"], polled_at=polled_at),
        lat=float(record["lat"]),
        lon=float(record["lon"]),
        hdg=int(record["hdg"]),
        pid=int(record["pid"]),
        rt=text(record, "rt"),
        des=text(record, "des"),
        pdist=int(record["pdist"]),
        dly=delayed(record),
        spd=int(record["spd"]),
        tatripid=text(record, "tatripid"),
        tablockid=text(record, "tablockid"),
        origtatripno=text(record, "origtatripno"),
        zone=record["zone"] or None,
        mode=int(record["mode"]),
        psgld=None if psgld == "N/A" else psgld,
        stopid=record.get("stopid"),
        stopstatus=optional_int(record, "stopstatus"),
        timepointid=optional_int(record, "timepointid"),
        sequence=optional_int(record, "sequence"),
        gtfsseq=optional_int(record, "gtfsseq"),
        srvtmstmp=to_utc(record["srvtmstmp"], polled_at=polled_at) if "srvtmstmp" in record else None,
        blk=optional_int(record, "blk"),
        stst=optional_int(record, "stst"),
        stsd=date.fromisoformat(record["stsd"]) if "stsd" in record else None,
    )


def bustime_response(body: bytes) -> dict[str, Any]:
    """The `bustime-response` object of a body. Raises MalformedResponse when there isn't one."""
    try:
        response = json.loads(body)["bustime-response"]
    except (ValueError, KeyError, TypeError) as error:
        raise MalformedResponse(f"body: not a bus tracker response ({type(error).__name__})") from error
    if not isinstance(response, dict):
        raise MalformedResponse("bustime-response: not an object")
    return response


def parse_errors(response: dict[str, Any]) -> tuple[ErrorEntry, ...]:
    """The `error` entries. One without a message makes the whole body malformed: we can't tell what it reports."""
    try:
        return tuple(
            ErrorEntry(msg=text(entry, "msg"), rt=entry.get("rt"), vid=entry.get("vid"))
            for entry in response.get("error", [])
        )
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise MalformedResponse(f"error: an entry with no msg ({type(error).__name__})") from error


def parse_vehicles(body: bytes, *, polled_at: datetime) -> VehicleParse:
    """The vehicles in one `getvehicles` response body, with malformed records dropped and counted.

    Args:
        polled_at: our own clock at the poll, timezone-naive UTC.

    Raises:
        MalformedResponse: the body isn't a Bus Tracker response.
    """
    response = bustime_response(body)
    vehicles: list[Vehicle] = []
    dropped = 0
    for record in response.get("vehicle", []):
        try:
            vehicles.append(parse_vehicle(record, polled_at=polled_at))
        except (KeyError, ValueError, TypeError):
            # Malformed data is never stored; the count is what tells "all dropped" from "none sent".
            dropped += 1
    return VehicleParse(vehicles=tuple(vehicles), dropped=dropped, errors=parse_errors(response))
