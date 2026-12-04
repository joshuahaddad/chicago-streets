"""`getpatterns`: the pattern record and its points, the body asked by pattern ID, and what the client returns.

A pattern (`pid`) is one path a bus follows, including a detour. Its points (`pt`) are stops (`typ`
"S") and waypoints ("W") in `seq` order; a detour pattern also has `dtrid` and the original path's
points (`dtrpt`). The rules are in docs/design/0002-bus-tracker-client.md, and where CTA differs from
the guide the parser follows what CTA sends (tests/fixtures/bus_tracker/README.md):

- One malformed point drops the whole pattern, so its `pid` is retried: a path with a point missing
  would place a vehicle's `pdist` on the wrong line.
- `ln` and a stop's `pdist` are floats in feet: newer patterns send fractions, such as 89371.52.
- A waypoint's `pdist` is `None`. CTA sends 0.0 for every waypoint, but `pdist` is the distance from
  the pattern's start, which the guide gives for stops only.
"""

from dataclasses import dataclass
from typing import Any, Literal

from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.response import Parsed
from chicago_streets.ingest.utils import text

STOP = "S"
WAYPOINT = "W"


@dataclass(frozen=True, kw_only=True)
class PatternPoint:
    """One point of a pattern: a stop, with its ID, name and distance, or a waypoint, with none of them."""

    seq: int
    typ: Literal["S", "W"]
    lat: float
    lon: float
    stpid: str | None
    stpnm: str | None
    pdist: float | None

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "PatternPoint":
        """One `pt` or `dtrpt` entry.

        Raises:
            KeyError, ValueError or TypeError: a required field is missing or malformed, a stop lacks
            `stpid`, `stpnm` or `pdist`, or `typ` is neither "S" nor "W".
        """
        seq, lat, lon = int(record["seq"]), float(record["lat"]), float(record["lon"])
        typ = record["typ"]
        if typ == STOP:
            return cls(
                seq=seq,
                typ=STOP,
                lat=lat,
                lon=lon,
                stpid=text(record, "stpid"),
                stpnm=text(record, "stpnm"),
                pdist=float(record["pdist"]),
            )
        if typ == WAYPOINT:
            return cls(seq=seq, typ=WAYPOINT, lat=lat, lon=lon, stpid=None, stpnm=None, pdist=None)
        raise ValueError(f"typ: {typ!r} is neither {STOP!r} nor {WAYPOINT!r}")


@dataclass(frozen=True, kw_only=True)
class Pattern:
    """One pattern from `getpatterns`. Fields are as in the v3 guide's pattern schema (p.22).

    `points` is the path (`pt`). `dtrid` and `detour_points` (`dtrpt`, the original path) are set only
    for a pattern a detour created.
    """

    pid: int
    ln: float
    rtdir: str
    dtrid: str | None
    points: tuple[PatternPoint, ...]
    detour_points: tuple[PatternPoint, ...]

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "Pattern":
        """One `ptr` entry, with every point parsed.

        Raises:
            KeyError, ValueError or TypeError: a required field is missing or malformed, the pattern has
            no points, or any point is malformed.
        """
        points = tuple(PatternPoint.from_record(point) for point in record["pt"])
        if not points:
            raise ValueError("pt: no points")
        return cls(
            pid=int(record["pid"]),
            ln=float(record["ln"]),
            rtdir=text(record, "rtdir"),
            dtrid=record.get("dtrid"),
            points=points,
            detour_points=tuple(PatternPoint.from_record(point) for point in record.get("dtrpt", [])),
        )


def parse_patterns(body: bytes) -> Parsed[Pattern]:
    """A `getpatterns` body, asked by pattern ID (`pid`).

    Raises:
        MalformedResponse: the body isn't a Bus Tracker response.
    """
    return Parsed.from_body(body, entries="ptr", by="pid", parse=Pattern.from_record)


@dataclass(frozen=True, kw_only=True)
class PatternsResult:
    """What one `get_patterns` call returns. `empty` and `failed` are pattern IDs; otherwise as `VehiclesResult`."""

    records: tuple[RequestRecord[Pattern], ...]
    patterns: tuple[Pattern, ...]
    dropped: int
    empty: tuple[str, ...]
    failed: tuple[str, ...]
