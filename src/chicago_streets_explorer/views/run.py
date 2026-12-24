"""Run: whether one run's labels are right.

`GET /api/run/{day}/{vid}/{stst}` lays a run out on one axis, the distance along everything it drove, so a run that
changes pattern partway reads as one path. The verdicts are the file's. The labeller's own `clean` says how the
patterns join, given only the pings that were kept.
"""

import bisect
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl
import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from psycopg.rows import dict_row

from chicago_streets.labels.labeller import PatternKey, Ping, Stop, clean
from chicago_streets_explorer.database import read_only_url
from chicago_streets_explorer.responses import arrow_response, json_rows
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.shared import Json, one
from chicago_streets_explorer.store import Store, StoreDep
from chicago_streets_explorer.verdicts import (
    BACKWARD,
    BEFORE_START,
    KEPT,
    NO_PATTERN,
    OFF_START,
    STALE,
    TOO_FAST,
    VERDICTS,
)

router = APIRouter(prefix="/api/run")

# The feet left between two stretches that don't join.
APART_FT = 2000

type MaybeKey = tuple[int, datetime | None]  # A PatternKey, or a pid with no stored version.

# The first day CTA's predictions are stored for.
FIRST_CTA_DAY = date(2026, 12, 19)
# CTA names a stop at most 30 minutes ahead, so a run's first stops are predicted before its first ping.
CTA_BEFORE = timedelta(minutes=45)
# MATERIALIZED, so that only the few dozen requests that asked for this bus have their bodies read, by primary key.
CTA_ASKS = """
    WITH asked AS MATERIALIZED (
        SELECT poll_id, request_number, request_start_time FROM request_log
        WHERE call = 'getpredictions' AND error IS NULL
          AND request_start_time >= %(start)s AND request_start_time <= %(end)s
          AND %(vid)s = ANY(string_to_array(params->>'vid', ','))
    )
    SELECT request_start_time AS made_at, p->>'stpid' AS stpid, (p->>'prdtm')::bigint AS at, p->>'typ' AS typ,
           (p->>'tmstmp')::bigint AS cta_at, (p->>'dstp')::int AS feet_away, (p->>'dly')::bool AS delayed
    FROM asked JOIN raw_body b USING (poll_id, request_number)
    CROSS JOIN LATERAL jsonb_path_query(
        convert_from(b.body, 'UTF8')::jsonb,
        '$."bustime-response".prd[*] ? (@.vid == $vid && @.stst == $stst && @.stsd == $stsd)',
        jsonb_build_object('vid', %(vid)s::text, 'stst', %(stst)s::int, 'stsd', %(stsd)s::text)
    ) p
    ORDER BY made_at, at, feet_away
"""

DROPPED = [verdict for verdict in VERDICTS if verdict not in (KEPT, BEFORE_START)]


@dataclass(kw_only=True)
class Stretch:
    """A part of the run on one pattern version, drawn with its `pdist` 0 at `offset` feet.

    Stretches with the same `track` join: the labeller interpolates across them. `track` is None for one whose pings
    were all dropped. `stops` are the ones the run was expected to pass on it, as indexes `first` to `end`.
    """

    pid: int
    version: datetime | None
    track: int | None
    since: datetime
    offset: float = 0.0
    first: int = 0
    end: int = 0

    @property
    def key(self) -> MaybeKey:
        return (self.pid, self.version)


@dataclass(kw_only=True)
class Layout:
    """A run's stretches, bottom first."""

    stretches: list[Stretch] = field(default_factory=list)

    def of(self, pid: int, version: datetime | None, at: datetime) -> int:
        """The stretch a ping is drawn on: the latest one on its version that had begun, or the first on it.

        Failing its version, it is drawn on its pid's stretch: two versions of a pattern are nearly the same.
        """
        exact = [i for i, s in enumerate(self.stretches) if s.key == (pid, version)]
        on = exact or [i for i, s in enumerate(self.stretches) if s.pid == pid]
        begun = [i for i in on if self.stretches[i].since <= at]
        return (begun or on[:1])[-1]


def lay_out(
    pings: Sequence[Json], patterns: dict[PatternKey, tuple[Stop, ...]], lengths: dict[MaybeKey, float]
) -> Layout:
    """Where each stretch of the run goes on the axis, with stretches that don't join one above the other."""
    kept = [as_ping(p) for p in pings if p["verdict"] == KEPT]
    groups: list[list[Stretch]] = []
    for number, track in enumerate(clean(kept, patterns)):
        groups.append(
            [
                Stretch(
                    pid=s.key[0],
                    version=s.key[1],
                    track=number,
                    since=track.kept[0].tmstmp,
                    offset=s.offset,
                    first=s.first,
                    end=s.end,
                )
                for s in track.segments
            ]
        )
        for before, after in zip(groups[-1], groups[-1][1:], strict=False):
            after.since = first_seen(kept, after.key, before.since)
    drawn = {s.pid for group in groups for s in group}
    # A pid's pings with a version come first, so its stretch has a line where there is one.
    for p in sorted(pings, key=lambda p: p["version"] is None):
        key = (p["pid"], p["version"])
        if p["pid"] in drawn:
            continue
        drawn.add(p["pid"])
        stops = patterns.get(key, ()) if not kept else ()
        groups.append([Stretch(pid=key[0], version=key[1], track=None, since=p["tmstmp"], end=len(stops))])

    top = 0.0
    layout = Layout()
    for n, group in enumerate(sorted(groups, key=lambda group: group[0].since)):
        base = top + APART_FT if n else 0.0
        for stretch in group:
            stretch.offset += base
            seen = max((p["pdist"] for p in pings if p["pid"] == stretch.pid), default=0)
            top = max(top, stretch.offset + max(lengths.get(stretch.key, 0.0), seen))
            layout.stretches.append(stretch)
    return layout


def first_seen(kept: Sequence[Ping], key: MaybeKey, after: datetime) -> datetime:
    """When the run first reported a pattern version, at or past `after`."""
    return next(p.tmstmp for p in kept if p.key == key and p.tmstmp >= after)


def as_ping(p: Json) -> Ping:
    """A row of the pings file as the labeller's own ping."""
    return Ping(tmstmp=p["tmstmp"], pid=p["pid"], version=p["version"], pdist=p["pdist"], lat=p["lat"], lon=p["lon"])


def judged_by(pings: Sequence[Json]) -> None:
    """Give each ping `against`, the time of the earlier ping it was judged by, None when there is none."""
    placed: Json | None = None  # The last ping that was where its pdist says.
    kept: Json | None = None
    for p in pings:
        verdict = p["verdict"]
        judge = placed if verdict == STALE else kept if verdict in (KEPT, BACKWARD, TOO_FAST) else None
        p["against"] = None if judge is None else judge["tmstmp"]
        if verdict == KEPT:
            kept = p
        if verdict not in (NO_PATTERN, OFF_START, STALE):
            placed = p


def brackets(labels: Sequence[Json], pings: Sequence[Json]) -> None:
    """Give each label the two kept pings its departure lies between, `from_ping` and `to_ping`.

    They are left out when they aren't `bracket_s` apart: a withdrawn label may come from pings judged otherwise since.
    """
    kept = [p["tmstmp"] for p in pings if p["verdict"] == KEPT]
    for label in labels:
        label["from_ping"] = label["to_ping"] = None
        if label["departed_at"] is None:
            continue
        after = bisect.bisect_right(kept, label["departed_at"])
        if 0 < after < len(kept) and (kept[after] - kept[after - 1]).total_seconds() == label["bracket_s"]:
            label["from_ping"], label["to_ping"] = kept[after - 1], kept[after]


LABEL_FIELDS = (
    "arrived_at", "departed_at", "bracket_s", "pattern_gap_s", "pattern_backfilled", "known_at", "withdrawn",
    "scheduled_at", "delay_s", "from_ping", "to_ping",
)  # fmt: skip


def run_stops(
    layout: Layout, patterns: dict[PatternKey, tuple[Stop, ...]], names: dict[str, str], labels: Sequence[Json]
) -> list[Json]:
    """Every stop the run was expected to pass, in the order it walks them, each with its label if it has one.

    A label for any other stop, as a withdrawn one can be, comes last with `expected` false.
    """
    by_visit = {(label["stpid"], label["visit"]): label for label in labels}
    visits: Counter[str] = Counter()
    rows: list[Json] = []
    for i, stretch in enumerate(layout.stretches):
        if stretch.version is None:
            continue
        for stop in patterns[stretch.pid, stretch.version][stretch.first : stretch.end]:
            visits[stop.stpid] += 1
            visit = visits[stop.stpid]
            row = {"stpid": stop.stpid, "visit": visit, "seq": stop.seq, "pid": stretch.pid, "stretch": i}
            place = {"lat": stop.lat, "lon": stop.lon, "along": stretch.offset + stop.pdist, "expected": True}
            rows.append(row | place | label_fields(by_visit.pop((stop.stpid, visit), None)))
    for label in by_visit.values():
        stops = patterns.get((label["pid"], label["version"]), ())
        stop = next((s for s in stops if s.seq == label["seq"]), None)
        row = {name: label[name] for name in ("stpid", "visit", "seq", "pid")}
        i = next((i for i, s in enumerate(layout.stretches) if s.pid == label["pid"]), None)
        place = {
            "stretch": i,
            "lat": None if stop is None else stop.lat,
            "lon": None if stop is None else stop.lon,
            "along": None if stop is None or i is None else layout.stretches[i].offset + stop.pdist,
            "expected": False,
        }
        rows.append(row | place | label_fields(label))
    return [row | {"stpnm": names.get(row["stpid"], row["stpid"])} for row in rows]


def label_fields(label: Json | None) -> Json:
    """A stop's label, every field null when it has none."""
    return {name: None if label is None else label[name] for name in LABEL_FIELDS}


def epoch(row: Json) -> Json:
    """`row` with its times in epoch milliseconds."""
    return {
        k: int(v.replace(tzinfo=ZoneInfo("UTC")).timestamp() * 1000) if isinstance(v, datetime) else v
        for k, v in row.items()
    }


def run_row(store: Store, day: date, vid: str, stst: int) -> Json:
    """The run's row of runs.parquet, its times as datetimes. Raises NotExported when there is none."""
    found = store.scan(day, "runs").filter(pl.col("vid") == vid, pl.col("stst") == stst).collect()
    return one(found.to_dicts(), f"no run {day}/{vid}/{stst}")


@router.get("/find")
def find(day: date, store: StoreDep, rt: str | None = None, pid: int | None = None) -> Response:
    """The day's runs with what makes one suspicious, as Arrow: all of them, or a route's or a pattern's."""
    wanted = [pl.lit(True)]
    if rt is not None:
        wanted.append(pl.col("rts").list.contains(rt))
    if pid is not None:
        wanted.append(pl.col("pids").list.contains(pid))
    runs = store.scan(day, "runs").filter(*wanted)
    return arrow_response(
        runs.select(
            "rt", "vid", "stst", "des", "trip_id", "first_ping", "pings", *DROPPED, BEFORE_START,
            pl.sum_horizontal(DROPPED).alias("dropped"),
            pl.col("pids").cast(pl.List(pl.String)).list.join(", ").alias("pids"),
            pl.col("pids").list.len().alias("patterns"),
            "stops_expected", "stops_labelled", "withdrawn", "max_bracket_s", "max_gap_s", "max_place_error_ft",
            "median_delay_s",
        ).collect()
    )  # fmt: skip


@router.get("/{day}/{vid}/{stst}")
def run(day: date, vid: str, stst: int, store: StoreDep) -> Json:
    """The run laid out: its stretches with their pattern lines, every ping, and every stop's label."""
    row = run_row(store, day, vid, stst)
    this = (pl.col("rt").is_in(row["rts"]), pl.col("vid") == vid, pl.col("stst") == stst)
    pings = store.scan(day, "pings").filter(*this).sort("tmstmp").drop("vid", "stst").collect().to_dicts()
    labels = store.scan(day, "labels").filter(*this).sort("departed_at").collect().to_dicts()

    keys = {(p["pid"], p["version"]) for p in pings if p["version"] is not None}
    keys |= {(label["pid"], label["version"]) for label in labels if label["version"] is not None}
    pids = pl.col("pid").is_in([pid for pid, _ in keys])
    points: dict[MaybeKey, pl.DataFrame] = {
        key: group.sort("seq").drop("pid", "version")
        for key, group in store.shared("pattern_points")
        .filter(pids)
        .collect()
        .partition_by("pid", "version", as_dict=True)
        .items()
        if key in keys
    }
    versions: dict[MaybeKey, Json] = {
        (v["pid"], v["version"]): v
        for v in store.shared("pattern_versions")
        .filter(pids)
        .select("pid", "version", "rtdir", "ln")
        .collect()
        .to_dicts()
    }
    patterns: dict[PatternKey, tuple[Stop, ...]] = {
        key: tuple(  # pyright: ignore[reportAssignmentType]
            Stop(seq=s["seq"], stpid=s["stpid"], pdist=s["pdist"], lat=s["lat"], lon=s["lon"])
            for s in group.filter(pl.col("typ") == "S").to_dicts()
        )
        for key, group in points.items()
    }
    stpids = {stop.stpid for stops in patterns.values() for stop in stops} | {label["stpid"] for label in labels}
    named = store.shared("pattern_points").filter(pl.col("stpid").is_in(stpids)).unique("stpid", keep="last")
    names = dict(named.select("stpid", "stpnm").collect().iter_rows())

    layout = lay_out(pings, patterns, {key: v["ln"] for key, v in versions.items()})
    for p in pings:
        p["stretch"] = layout.of(p["pid"], p["version"], p["tmstmp"])
        p["along"] = layout.stretches[p["stretch"]].offset + p["pdist"]
    judged_by(pings)
    brackets(labels, pings)
    return {
        "day": str(day),
        "run": epoch(row),
        "stretches": [
            epoch(
                {"pid": s.pid, "version": s.version, "track": s.track, "since": s.since, "offset": s.offset}
                | {name: versions.get(s.key, {}).get(name) for name in ("rtdir", "ln")}
                | {"points": json_rows(points[s.key]) if s.key in points else []}
            )
            for s in layout.stretches
        ],
        "pings": [epoch(p) for p in pings],
        "stops": [epoch(s) for s in run_stops(layout, patterns, names, labels)],
    }


@router.get("/{day}/{vid}/{stst}/near")
def near(day: date, vid: str, stst: int, store: StoreDep) -> dict[str, list[dict[str, Any]]]:
    """`bus`: the vehicle's runs that day, in order. `trip`: the runs of the same scheduled start, route and pattern
    on every exported day, oldest first. A trip has another id in each feed, so the id isn't asked for."""
    row = run_row(store, day, vid, stst)
    shown = ("rt", "vid", "stst", "des", "stops_expected", "stops_labelled", "median_delay_s")
    bus = store.scan(day, "runs").filter(pl.col("vid") == vid).sort("first_ping").select(*shown).collect()
    shares_pattern = pl.col("pids").list.set_intersection(pl.lit(row["pids"], dtype=pl.List(pl.Int32))).list.len() > 0
    same = pl.col("rt").is_in(row["rts"]) & (pl.col("stst") == stst) & shares_pattern
    trip = store.scan_days("runs").filter(same).sort("day", "first_ping").select("day", *shown).collect()
    return {"bus": json_rows(bus), "trip": json_rows(trip)}


@router.get("/{day}/{vid}/{stst}/cta")
def cta(day: date, vid: str, stst: int, store: StoreDep, request: Request) -> dict[str, list[Json]]:
    """Every forecast CTA gave for the run, oldest first, from Postgres. A run nobody asked about has none.

    One of `asks` is a request that named this bus: when it was made, when CTA made its forecast, and the time of
    each stop in it, soonest first.
    """
    if day < FIRST_CTA_DAY:
        raise HTTPException(404, f"CTA's predictions are stored from {FIRST_CTA_DAY}")
    row = run_row(store, day, vid, stst)
    settings: Settings = request.app.state.settings
    if settings.database_url is None:
        raise HTTPException(503, "CTA's predictions are read from Postgres, and DATABASE_URL isn't set")
    values = {
        "start": row["first_ping"] - CTA_BEFORE,
        "end": row["last_ping"],
        "vid": vid,
        "stst": stst,
        "stsd": str(day),
    }
    try:
        with (
            psycopg.connect(read_only_url(settings.database_url, timeout_s=settings.query_timeout_s)) as conn,
            conn.cursor(row_factory=dict_row) as rows,
        ):
            found = rows.execute(CTA_ASKS, values).fetchall()
    except psycopg.errors.QueryCanceled:
        raise HTTPException(504, f"Postgres took over {settings.query_timeout_s} s to find the predictions") from None
    except psycopg.OperationalError:
        # Its message can hold the URL, so it goes no further.
        raise HTTPException(503, "Postgres can't be reached") from None
    return {"asks": asks(found)}


def asks(predictions: Sequence[Json]) -> list[Json]:
    """Predictions, in the order they were asked for, as one forecast a request."""
    return [
        epoch(
            {
                "made_at": made_at,
                "cta_at": stops[0]["cta_at"],
                "delayed": any(s["delayed"] for s in stops),
                "stops": [
                    {
                        "stpid": s["stpid"],
                        "at": s["at"],
                        "kind": "departure" if s["typ"] == "D" else "arrival",
                        "feet_away": s["feet_away"],
                    }
                    for s in stops
                ],
            }
        )
        for made_at, group in groupby(predictions, key=lambda p: p["made_at"])
        for stops in [list(group)]
    ]
