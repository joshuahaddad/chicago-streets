"""`getvehicles`: the vehicle record, the body asked by route, and what `CTABusAPI.get_vehicles` returns.

The rules are in docs/design/0002-bus-tracker-client.md:

- Types are converted from the JSON's: `lat`, `lon` and `hdg` arrive as strings.
- A field the schema marks optional is `None` when absent, and so is `spd`, which CTA never sends.
  A documented intentional null (`psgld` "N/A", a blank `zone`) is `None`. A missing `dly` means
  not delayed.
- `tmstmp` and `srvtmstmp` are Chicago local time with no offset; they become timezone-naive UTC.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from chicago_streets.ingest.bus_tracker.fields import blank_or_na, delayed, to_utc
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.response import Parsed
from chicago_streets.ingest.utils import optional_int, text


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


def parse_vehicles(body: bytes, *, polled_at: datetime) -> Parsed[Vehicle]:
    """A `getvehicles` body, asked by route.

    Args:
        polled_at: our own clock at the poll, timezone-naive UTC, for the repeated hour.

    Raises:
        MalformedResponse: the body isn't a Bus Tracker response.
    """
    return Parsed.from_body(
        body, entries="vehicle", by="rt", parse=lambda record: Vehicle.from_record(record, polled_at=polled_at)
    )


@dataclass(frozen=True, kw_only=True)
class VehiclesResult:
    """What one `get_vehicles` call returns.

    `records` holds one `RequestRecord` for every request sent, a timeout included: the poller logs,
    stores and counts each one. `failed_routes` are the routes still pending when attempts ran out;
    their vehicles that did parse are in `vehicles`.
    """

    records: tuple[RequestRecord[Vehicle], ...]
    vehicles: tuple[Vehicle, ...]
    dropped: int
    empty_routes: tuple[str, ...]
    failed_routes: tuple[str, ...]
