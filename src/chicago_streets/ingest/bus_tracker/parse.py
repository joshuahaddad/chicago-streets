"""Bus Tracker JSON into typed records.

Frozen records, each built from CTA's JSON by a classmethod, with no I/O: they take a response body
and our own poll time. The rules are in docs/design/0002-bus-tracker-client.md:

- Types are converted from the JSON's: `lat`, `lon` and `hdg` arrive as strings.
- A field the schema marks optional is `None` when absent, and so is `spd`, which CTA never sends.
  A documented intentional null (`psgld` "N/A", a blank `zone`) is `None`. A missing `dly` means
  not delayed.
- `tmstmp` is Chicago local time with no offset; it becomes timezone-naive UTC.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.utils import optional_int, text

CHICAGO = ZoneInfo("America/Chicago")
TIMESTAMP_FORMAT = "%Y%m%d %H:%M:%S"  # Every call passes tmres=s.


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


def delayed(record: dict[str, Any]) -> bool:
    """`dly`: missing means not delayed. Anything but a JSON boolean is malformed, since bool("false") is True."""
    value = record.get("dly", False)
    if not isinstance(value, bool):
        raise ValueError(f"dly: {value!r} is not a boolean")
    return value


def bustime_response(body: bytes) -> dict[str, Any]:
    """The `bustime-response` object of a body. Raises MalformedResponse when there isn't one."""
    try:
        response = json.loads(body)["bustime-response"]
    except (ValueError, KeyError, TypeError) as error:
        raise MalformedResponse(f"body: not a bus tracker response ({type(error).__name__})") from error
    if not isinstance(response, dict):
        raise MalformedResponse("bustime-response: not an object")
    return response


def dropped_route(record: object) -> str | None:
    """The route of a malformed record, if it can be read: a record that isn't an object, or has no `rt`, has none."""
    if not isinstance(record, dict):
        return None
    rt = cast(dict[str, Any], record).get("rt")
    return None if rt is None else str(rt)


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
    spd: int | None  # The schema requires it, but CTA sends none (tests/fixtures/bus_tracker).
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

    @classmethod
    def from_record(cls, record: dict[str, Any], *, polled_at: datetime) -> "Vehicle":
        """One vehicle record.

        Raises:
            KeyError, ValueError or TypeError: a required field is missing or malformed.
        """
        psgld = text(record, "psgld")
        return cls(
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
            spd=optional_int(record, "spd"),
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


@dataclass(frozen=True, kw_only=True)
class ErrorEntry:
    """One `error` entry in a response. `rt` or `vid` names what it is about; neither means the whole request."""

    msg: str
    rt: str | None
    vid: str | None

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ErrorEntry":
        """One error entry. Raises KeyError or ValueError when it has no message."""
        return cls(msg=text(record, "msg"), rt=record.get("rt"), vid=record.get("vid"))


@dataclass(frozen=True, kw_only=True)
class VehicleParse:
    """What one `getvehicles` body holds once parsed: the vehicles, the dropped records, and the errors.

    `dropped_routes` has the `rt` of each malformed record that was dropped, or `None` when even its
    `rt` couldn't be read, so the client can retry those routes. The errors are reported as sent: what
    each one means (empty, retry, raise) is the client's decision.
    """

    vehicles: tuple[Vehicle, ...]
    dropped_routes: tuple[str | None, ...]
    errors: tuple[ErrorEntry, ...]

    @classmethod
    def from_body(cls, body: bytes, *, polled_at: datetime) -> "VehicleParse":
        """The vehicles in one `getvehicles` response body, with malformed records dropped and counted.

        An error entry with no message makes the whole body malformed, not dropped: a dropped error
        could be the daily limit.

        Args:
            polled_at: our own clock at the poll, timezone-naive UTC.

        Raises:
            MalformedResponse: the body isn't a Bus Tracker response.
        """
        response = bustime_response(body)
        vehicles: list[Vehicle] = []
        dropped_routes: list[str | None] = []
        for record in response.get("vehicle", []):
            try:
                vehicles.append(Vehicle.from_record(record, polled_at=polled_at))
            except (KeyError, ValueError, TypeError, AttributeError):
                # Malformed data is never stored; the drops are what tell "all dropped" from "none sent".
                dropped_routes.append(dropped_route(record))
        try:
            errors = tuple(ErrorEntry.from_record(entry) for entry in response.get("error", []))
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            raise MalformedResponse(f"error: an entry with no msg ({type(error).__name__})") from error
        return cls(vehicles=tuple(vehicles), dropped_routes=tuple(dropped_routes), errors=errors)
