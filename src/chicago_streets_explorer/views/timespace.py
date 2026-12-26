"""Time-space: how the buses on a pattern move together, against distance along it.

A pattern shares its road with the route's other patterns, so the answers place every bus of the route on the chosen
pattern's stops. Other routes on the same street are left out.
"""

from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any

import polars as pl
from fastapi import APIRouter, Response

from chicago_streets_explorer.responses import arrow_response, json_rows
from chicago_streets_explorer.shared import route_order
from chicago_streets_explorer.store import NotExported, Store, StoreDep

router = APIRouter(prefix="/api/timespace")

RUN = ["vid", "stst"]
# CTA answers about every 30 s, so a run in progress gives nearly 2 pings a minute.
HOLE_PINGS_A_MINUTE = 0.5
HOLE_MINUTES = 3
# Fewer runs than this, and a quiet minute can be one bus losing its signal.
HOLE_RUNS = 20
UNJUDGED_SHARE = 0.3
BUNCHED_S = 60
GAP_S = 900

type Json = dict[str, Any]


def minutes(column: str) -> pl.Expr:
    """A time as whole minutes since 1970."""
    return (pl.col(column).dt.epoch("ms") // 60_000).cast(pl.Int32)


@lru_cache(maxsize=64)
def holes(store: Store, day: date, _exported_at: int) -> list[Json]:
    """The stretches when the whole city went quiet or unjudged, so a view can show a hole as one.

    `silent`: runs were on the road and few pings arrived. `unjudged`: pings arrived, but many had no stored pattern,
    so they have no label. `from` and `to` are epoch milliseconds.
    """
    pings = (
        store.scan(day, "pings")
        .group_by(minutes("tmstmp").alias("minute"))
        .agg(pl.len().alias("pings"), (pl.col("verdict") == "no_pattern").mean().alias("unjudged"))
        .collect(engine="streaming")
    )
    runs = store.scan(day, "runs").select(minutes("first_ping").alias("first"), minutes("last_ping").alias("last"))
    span = runs.collect()
    if span.is_empty():
        return []
    steps = pl.concat(
        [
            span.select(minute="first", step=pl.lit(1)),
            span.select(minute=pl.col("last") + 1, step=pl.lit(-1)),
        ]
    )
    by_minute = (
        span.select(minute=pl.int_range(pl.col("first").min(), pl.col("last").max() + 1, dtype=pl.Int32))
        .join(steps.group_by("minute").agg(pl.col("step").sum()), on="minute", how="left")
        .join(pings, on="minute", how="left")
        .sort("minute")
        .with_columns(pl.col("step").fill_null(0).cum_sum().alias("active"), pl.col("pings").fill_null(0))
        .filter(pl.col("active") >= HOLE_RUNS)
        .with_columns(
            pl.when(pl.col("pings") < HOLE_PINGS_A_MINUTE * pl.col("active"))
            .then(pl.lit("silent"))
            .when(pl.col("unjudged") > UNJUDGED_SHARE)
            .then(pl.lit("unjudged"))
            .alias("kind")
        )
        .drop_nulls("kind")
    )
    found = (
        by_minute.with_columns(
            ((pl.col("minute").diff() != 1) | (pl.col("kind") != pl.col("kind").shift()))
            .fill_null(True)
            .cum_sum()
            .alias("hole")
        )
        .group_by("hole", maintain_order=True)
        .agg(
            pl.col("kind").first(),
            pl.col("minute").min().alias("from"),
            (pl.col("minute").max() + 1).alias("to"),
        )
        .filter(pl.col("to") - pl.col("from") >= HOLE_MINUTES)
        .with_columns(pl.col("from", "to").cast(pl.Int64) * 60_000)
        .drop("hole")
    )
    return found.to_dicts()


def day_holes(store: Store, day: date) -> list[Json]:
    """`holes` of the day's present export."""
    return holes(store, day, store.manifest(day)["exported_at"])


def route_of(store: Store, day: date, pid: int, rt: str | None) -> str:
    """The route asked for, or else the one that ran the pattern most that day."""
    if rt is not None:
        return rt
    ran = store.scan(day, "runs").filter(pl.col("pids").list.contains(pid)).group_by("rt").len()
    found = ran.sort("len", "rt", descending=[True, False]).collect()
    if found.is_empty():
        raise NotExported(f"nothing ran on pattern {pid} on {day}")
    return found["rt"][0]


def stops_of(store: Store, versions: pl.LazyFrame) -> pl.LazyFrame:
    """The stops of some (`pid`, `version`), with `visit` counting a stop the pattern passes twice."""
    return (
        store.shared("pattern_points")
        .filter(pl.col("typ") == "S")
        .join(versions, on=["pid", "version"], how="semi")
        .sort("pid", "version", "seq")
        .with_columns(pl.int_range(1, pl.len() + 1).over("pid", "version", "stpid").cast(pl.Int16).alias("visit"))
        .select("pid", "version", "seq", "stpid", "visit", "stpnm", "pdist")
    )


def day_versions(labels: pl.LazyFrame, store: Store) -> pl.LazyFrame:
    """The version of each pattern most of these labels are on, or the newest for a pattern with no label."""
    used = (
        labels.group_by("pid", "version").len().sort("len", "version").unique("pid", keep="last", maintain_order=True)
    )
    newest = store.shared("pattern_versions").sort("version").unique("pid", keep="last").select("pid", "version")
    return pl.concat([used.select("pid", "version"), newest.join(used, on="pid", how="anti")])


def day_start(day: date) -> datetime:
    """Second 0 of the service day in UTC: noon in Chicago less 12 hours."""
    noon = pl.Series([datetime(day.year, day.month, day.day, 12)]).dt.replace_time_zone("America/Chicago")
    return noon.dt.convert_time_zone("UTC").dt.replace_time_zone(None)[0] - timedelta(hours=12)


def timetable(store: Store, day: date, rt: str, labels: pl.LazyFrame, stops: pl.LazyFrame) -> pl.DataFrame:
    """When each scheduled trip of the route is due at each of `stops`, one row a trip and stop.

    The files hold a due time only where a run was labelled. A stop without one takes the time from the start of the
    trip nearest in the day on the same pattern, and is marked `estimated`. A missing trip on a pattern nothing ran is
    left out. `kind` is `run`, `missing`, or `maybe` for a missing trip that a run without a trip may have been.
    `route_pings` is only for a trip that isn't a run. It is 0 when nothing was heard from the route, which says
    nothing about the trip.
    """
    begin = pl.lit(day_start(day), dtype=pl.Datetime("ms"))
    known = (
        labels.drop_nulls("scheduled_at")
        .select("pid", "stst", "stpid", "visit", ((pl.col("scheduled_at") - begin).dt.total_seconds()).alias("due"))
        .unique(["pid", "stst", "stpid", "visit"])
        .with_columns((pl.col("due") - pl.col("stst")).cast(pl.Int32).alias("after"))
    )
    ran = (
        known.select("pid", "stst")
        .unique()
        .with_columns(pl.lit("run").alias("kind"), pl.lit(None).alias("trip_id"), pl.lit(None).alias("route_pings"))
    )
    missing = (
        store.scan(day, "missing_trips")
        .filter(pl.col("rt") == rt)
        .select(
            "pid",
            "stst",
            pl.when("maybe_run").then(pl.lit("maybe")).otherwise(pl.lit("missing")).alias("kind"),
            "trip_id",
            "route_pings",
        )
    )
    trips = pl.concat([ran, missing.join(ran, on=["pid", "stst"], how="anti")], how="vertical_relaxed")
    key = ["pid", "stpid", "visit"]
    due = (
        trips.join(stops, on="pid")
        .sort("stst")
        .join_asof(
            known.sort("stst").select(*key, "stst", "after", pl.col("stst").alias("from_stst")),
            on="stst",
            by=key,
            strategy="nearest",
            check_sortedness=False,
        )
        .drop_nulls("after")
        .with_columns(
            (pl.col("stst") + pl.col("after")).alias("due"),
            (pl.col("stst") != pl.col("from_stst")).alias("estimated"),
        )
    )
    columns = ["pid", "stst", "kind", "trip_id", "route_pings", "place", "due", "estimated"]
    return due.select(columns).sort("pid", "stst", "place").collect()


def on_pattern(stops: pl.LazyFrame, chosen: pl.LazyFrame) -> pl.LazyFrame:
    """The stops that are also among the `chosen` pattern version's, with `place`, their index there."""
    mine = chosen.sort("seq").with_row_index("place")
    return stops.join(mine.select("stpid", "visit", pl.col("place").cast(pl.Int32)), on=["stpid", "visit"])


@router.get("/{day}/holes")
def get_holes(day: date, store: StoreDep) -> list[Json]:
    """When the whole city's pings stopped, or arrived without a stored pattern."""
    return day_holes(store, day)


@router.get("/{day}/patterns")
def patterns(day: date, store: StoreDep, rt: str | None = None) -> list[Json]:
    """The day's patterns, busiest first, with how evenly the route's buses pass the stop halfway along each.

    `bunched` is the share of buses within 60 s of the one ahead there, and `longest_s` the longest wait between two.
    `holes` says whether that wait has a hole in the data inside it.
    """
    on_route = [] if rt is None else [pl.col("rt") == rt]
    labels = store.scan(day, "labels").filter(*on_route, ~pl.col("withdrawn"))
    ran = store.scan(day, "runs").filter(*on_route).select("rt", pl.col("pids").alias("pid"), *RUN).explode("pid")
    versions = day_versions(labels, store)
    stops = stops_of(store, versions)
    ends = (
        stops.group_by("pid")
        .agg(
            pl.col("stpnm").first().alias("first_stop"),
            pl.col("stpnm").last().alias("last_stop"),
            pl.len().alias("stops"),
            pl.col("stpid").get(pl.len() // 2).alias("middle"),
        )
        .join(versions, on="pid")
        .join(store.shared("pattern_versions").select("pid", "version", "rtdir", "ln"), on=["pid", "version"])
        .drop("version")
    )
    busy = ran.group_by("rt", "pid").agg(pl.len().alias("runs")).join(ends, on="pid").collect()
    waits = (
        labels.join(busy.lazy().select("rt", stpid="middle").unique(), on=["rt", "stpid"], how="semi")
        .select("rt", "stpid", "departed_at")
        .sort("departed_at")
        .with_columns(pl.col("departed_at").diff().over("rt", "stpid").dt.total_milliseconds().alias("ms"))
        .drop_nulls("ms")
        .collect()
    )
    quiet = [
        (pl.col("departed_at").dt.epoch("ms") > hole["from"])
        & (pl.col("departed_at").dt.epoch("ms") - pl.col("ms") < hole["to"])
        for hole in day_holes(store, day)
    ]
    even = (
        waits.with_columns((pl.any_horizontal(quiet) if quiet else pl.lit(False)).alias("in_hole"))
        .group_by("rt", middle="stpid")
        .agg(
            (pl.col("ms") <= BUNCHED_S * 1000).mean().alias("bunched"),
            (pl.col("ms").filter(~pl.col("in_hole")).max() / 1000).alias("longest_s"),
            (pl.col("ms").filter(~pl.col("in_hole")).median() / 1000).alias("median_s"),
        )
    )
    missing = (
        store.scan(day, "missing_trips")
        .filter(*on_route, ~pl.col("maybe_run"))
        .group_by("rt", "pid")
        .agg(pl.len().alias("missing"))
        .collect()
    )
    found = busy.join(even, on=["rt", "middle"], how="left").join(missing, on=["rt", "pid"], how="left")
    ranked = found.with_columns(pl.col("missing").fill_null(0)).drop("middle")
    return json_rows(ranked.sort(pl.col("runs") * -1, *route_order(), "pid"))


@router.get("/{day}/{pid}/stops")
def pattern_stops(day: date, pid: int, store: StoreDep, rt: str | None = None) -> Json:
    """The route, and the chosen pattern's stops in the version most of the day's labels are on.

    `place` in the other answers is an index into `stops`. `versions` counts the versions its labels are on.
    """
    route = route_of(store, day, pid, rt)
    labels = store.scan(day, "labels").filter(pl.col("rt") == route, pl.col("pid") == pid)
    stops = json_rows(stops_of(store, day_versions(labels, store).filter(pl.col("pid") == pid)).collect())
    if not stops:
        raise NotExported(f"pattern {pid} isn't stored")
    version = stops[0]["version"]
    patterns_file = store.shared("pattern_versions").filter(
        pl.col("pid") == pid, pl.col("version").dt.epoch("ms") == version
    )
    return {
        "rt": route,
        "pid": pid,
        "version": version,
        "versions": labels.select(pl.col("version").n_unique()).collect().item(),
        **json_rows(patterns_file.select("rtdir", "ln").collect())[0],
        "stops": [{k: stop[k] for k in ("stpid", "stpnm", "pdist")} for stop in stops],
    }


@router.get("/{day}/{pid}/pings")
def pings(day: date, pid: int, store: StoreDep, rt: str | None = None) -> Response:
    """Every ping on the pattern, kept or not, by run and time. `delay_s` is the nearest departure's."""
    route = route_of(store, day, pid, rt)
    rows = (
        store.scan(day, "pings")
        .filter(pl.col("rt") == route, pl.col("pid") == pid)
        .select(*RUN, "tmstmp", "pdist", "verdict", "speed_mph")
        .sort("tmstmp")
    )
    delays = (
        store.scan(day, "labels")
        .filter(pl.col("rt") == route, pl.col("pid") == pid, ~pl.col("withdrawn"))
        .drop_nulls("delay_s")
        .select(*RUN, "departed_at", "delay_s")
        .sort("departed_at")
    )
    joined = rows.join_asof(
        delays,
        left_on="tmstmp",
        right_on="departed_at",
        by=RUN,
        strategy="nearest",
        coalesce=True,
        check_sortedness=False,
    ).sort(*RUN, "tmstmp")
    return arrow_response(joined.select(*RUN, "tmstmp", "pdist", "verdict", "speed_mph", "delay_s").collect())


@router.get("/{day}/{pid}/departures")
def departures(day: date, pid: int, store: StoreDep, rt: str | None = None) -> Response:
    """When every bus of the route left each stop of the chosen pattern, by run and stop.

    A run on another pattern has a row for each stop the two share, when they share two or more.
    """
    route = route_of(store, day, pid, rt)
    labels = store.scan(day, "labels").filter(pl.col("rt") == route)
    stops = stops_of(store, day_versions(labels, store))
    places = on_pattern(stops, stops.filter(pl.col("pid") == pid))
    rows = (
        labels.join(places.select("pid", "stpid", "visit", "place"), on=["pid", "stpid", "visit"])
        .filter(pl.len().over(RUN) > 1)
        .select(*RUN, "pid", "place", "departed_at", "scheduled_at", "delay_s", "bracket_s", "withdrawn")
        .sort(*RUN, "departed_at", "place")
    )
    return arrow_response(rows.collect())


@router.get("/{day}/{pid}/timetable")
def get_timetable(day: date, pid: int, store: StoreDep, rt: str | None = None) -> Response:
    """When every scheduled trip of the route is due at each stop of the chosen pattern, in service seconds."""
    route = route_of(store, day, pid, rt)
    labels = store.scan(day, "labels").filter(pl.col("rt") == route)
    stops = stops_of(store, day_versions(labels, store))
    places = on_pattern(stops, stops.filter(pl.col("pid") == pid))
    due = timetable(store, day, route, labels, places)
    return arrow_response(due.filter(pl.len().over("pid", "stst") > 1))
