"""Bus Tracker JSON into typed records.

Frozen records, each built from CTA's JSON by a classmethod, with no I/O: they take a response body
and our own poll time. The rules are in docs/design/0002-bus-tracker-client.md:

- Types are converted from the JSON's: `lat`, `lon` and `hdg` arrive as strings.
- A field the schema marks optional is `None` when absent, and so is `spd`, which CTA never sends.
  A documented intentional null (`psgld` "N/A", a blank `zone`) is `None`. A missing `dly` means
  not delayed.
- `getvehicles` times are Chicago local time with no offset; they become timezone-naive UTC.
- `getpredictions` is called with `unixTime=true`, so its times are UTC milliseconds, sent as strings.
  They are read directly, so a future `prdtm` needs no rule for the repeated hour. Where CTA's
  predictions differ from the guide, the parser follows what CTA sends: `psgld` is blank, not "N/A",
  `prdctdn` is text (minutes, or "DUE"), and `gtfsseq` and `nbus` are not sent.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.utils import optional_int, text

CHICAGO = ZoneInfo("America/Chicago")
TIMESTAMP_FORMAT = "%Y%m%d %H:%M:%S"  # Every call passes tmres=s.
UNIX_EPOCH = datetime(1970, 1, 1)

PredictionKey = Literal["stpid", "vid"]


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


def bustime_response(body: bytes) -> dict[str, Any]:
    """The `bustime-response` object of a body. Raises MalformedResponse when there isn't one."""
    try:
        response = json.loads(body)["bustime-response"]
    except (ValueError, KeyError, TypeError) as error:
        raise MalformedResponse(f"body: not a bus tracker response ({type(error).__name__})") from error
    if not isinstance(response, dict):
        raise MalformedResponse("bustime-response: not an object")
    return response


def dropped_id(record: object, field: str) -> str | None:
    """The ID a malformed record is about, if it can be read: none for a non-object, or one without `field`."""
    if not isinstance(record, dict):
        return None
    value = cast(dict[str, Any], record).get(field)
    return None if value is None else str(value)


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
            psgld=blank_or_na(text(record, "psgld")),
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
    """One `error` entry in a response. `rt`, `stpid` or `vid` names what it is about; none means the whole request."""

    msg: str
    rt: str | None
    stpid: str | None
    vid: str | None

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "ErrorEntry":
        """One error entry. Raises KeyError or ValueError when it has no message."""
        return cls(msg=text(record, "msg"), rt=record.get("rt"), stpid=record.get("stpid"), vid=record.get("vid"))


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
                dropped_routes.append(dropped_id(record, "rt"))
        return cls(vehicles=tuple(vehicles), dropped_routes=tuple(dropped_routes), errors=error_entries(response))


def error_entries(response: dict[str, Any]) -> tuple[ErrorEntry, ...]:
    """The `error` entries of a response.

    An entry with no message makes the whole body malformed, not dropped: a dropped error could be the daily limit.

    Raises:
        MalformedResponse: an entry has no message.
    """
    try:
        return tuple(ErrorEntry.from_record(entry) for entry in response.get("error", []))
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise MalformedResponse(f"error: an entry with no msg ({type(error).__name__})") from error


@dataclass(frozen=True, kw_only=True)
class Prediction:
    """One prediction from `getpredictions`. Fields are as in the v3 guide's prediction schema (p.28).

    `prdctdn` is kept although it is `prdtm` less `tmstmp` in minutes: it can rebuild either if one is lost.
    """

    tmstmp: datetime
    typ: str
    stpnm: str
    stpid: str
    vid: str
    dstp: int
    rt: str
    rtdd: str
    rtdir: str
    des: str
    prdtm: datetime
    tablockid: str
    tatripid: str
    origtatripno: str
    dly: bool
    dyn: int
    prdctdn: str
    zone: str | None
    psgld: str | None
    gtfsseq: int | None  # The schema requires it, but CTA sends none (tests/fixtures/bus_tracker).
    nbus: str | None
    stst: int | None
    stsd: date | None
    flagstop: int

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "Prediction":
        """One prediction record, from a call made with `unixTime=true`.

        Raises:
            KeyError, ValueError or TypeError: a required field is missing or malformed.
        """
        return cls(
            tmstmp=from_unix_ms(record["tmstmp"]),
            typ=text(record, "typ"),
            stpnm=text(record, "stpnm"),
            stpid=text(record, "stpid"),
            vid=text(record, "vid"),
            dstp=int(record["dstp"]),
            rt=text(record, "rt"),
            rtdd=text(record, "rtdd"),
            rtdir=text(record, "rtdir"),
            des=text(record, "des"),
            prdtm=from_unix_ms(record["prdtm"]),
            tablockid=text(record, "tablockid"),
            tatripid=text(record, "tatripid"),
            origtatripno=text(record, "origtatripno"),
            dly=delayed(record),
            dyn=int(record["dyn"]),
            prdctdn=text(record, "prdctdn"),
            zone=record["zone"] or None,
            psgld=blank_or_na(text(record, "psgld")),
            gtfsseq=optional_int(record, "gtfsseq"),
            nbus=record.get("nbus"),
            stst=optional_int(record, "stst"),
            stsd=date.fromisoformat(record["stsd"]) if "stsd" in record else None,
            flagstop=int(record["flagstop"]),
        )


@dataclass(frozen=True, kw_only=True)
class PredictionParse:
    """What one `getpredictions` body holds once parsed: the predictions, the dropped records, and the errors.

    `dropped_ids` has, for each malformed record that was dropped, the stop or vehicle ID the call asked
    by (`by`), or `None` when that couldn't be read, so the client can retry those IDs.
    """

    predictions: tuple[Prediction, ...]
    dropped_ids: tuple[str | None, ...]
    errors: tuple[ErrorEntry, ...]

    @classmethod
    def from_body(cls, body: bytes, *, by: PredictionKey) -> "PredictionParse":
        """The predictions in one `getpredictions` response body, with malformed records dropped and counted.

        Args:
            by: the parameter the call asked by, `stpid` or `vid`: what a dropped record is counted against.

        Raises:
            MalformedResponse: the body isn't a Bus Tracker response.
        """
        response = bustime_response(body)
        predictions: list[Prediction] = []
        dropped_ids: list[str | None] = []
        for record in response.get("prd", []):
            try:
                predictions.append(Prediction.from_record(record))
            except (KeyError, ValueError, TypeError, AttributeError):
                dropped_ids.append(dropped_id(record, by))
        return cls(predictions=tuple(predictions), dropped_ids=tuple(dropped_ids), errors=error_entries(response))
