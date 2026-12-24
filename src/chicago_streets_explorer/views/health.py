"""Health: where the data is weak.

Every measure is one entry of `MEASURES`, a bad part over a whole. The heatmaps, the figures for a day and the runs
behind a cell are all worked out from it, so a cell's count is the count of the list it opens.

A day is summed up once, by route and hour, into `health/` in the data folder. The file is named after the day's
`exported_at`, so a new export is summed up again.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, Literal

import polars as pl
from fastapi import APIRouter, HTTPException

from chicago_streets.ingest.gtfs.schedule import NEAR_SECONDS, stop_time_utc
from chicago_streets_explorer.responses import json_rows
from chicago_streets_explorer.shared import LONG_BRACKET_S, route_order
from chicago_streets_explorer.store import NotExported, Store, StoreDep

router = APIRouter(prefix="/api/health")

# Part of every summary's name: change it with the measures or the bins, and every day is summed up again.
VERSION = 1

GAP_BRACKET_S = 600
SILENCE_S = 120
FAR_FT = 300
FAR_DELAY_S = 900
UNCHECKED_S = 7200
# Runs listed behind a cell. The answer says how many there are in all.
MOST_RUNS = 300
# Ranking a route: how many standard errors below its share it is judged at, so two bad runs don't beat two hundred.
CAUTION = 2.0

type Json = dict[str, Any]
type Source = Literal["pings", "labels", "runs", "trips"]
type By = Literal["day-hour", "route-day", "route-hour"]


@dataclass(frozen=True, kw_only=True)
class Measure:
    """`bad` out of `of`, each summed over a source's rows, or the `median` of a column.

    `time` is what puts a row in an hour: a UTC time, or `stst` for a run and a trip. `worst` is what a run is known
    by in the list behind a cell, `at` a time on the run to replay it from, `time` unless given, and `order` what the
    list is sorted by, greatest first.
    """

    source: Source
    bad: pl.Expr
    of: pl.Expr = field(default_factory=lambda: pl.lit(1))
    time: str = "stst"
    at: str | None = None
    median: str | None = None
    worst: pl.Expr = field(default_factory=lambda: pl.lit(None, dtype=pl.Float64))
    order: tuple[pl.Expr, ...] = (pl.col("bad"), pl.col("worst").abs())


def share_over(column: str, limit: float, *, worst_first: bool = False) -> Measure:
    """The departures with `column` over `limit`, of those that have it."""
    order = (pl.col("worst").abs(), pl.col("bad")) if worst_first else (pl.col("bad"), pl.col("worst").abs())
    return Measure(
        source="labels",
        bad=CURRENT & (pl.col(column).abs() > limit),
        of=CURRENT & pl.col(column).is_not_null(),
        time="departed_at",
        worst=pl.when(CURRENT).then(column),
        order=order,
    )


def set_aside(which: pl.Expr) -> Measure:
    """The pings the labeller set aside, for the verdicts in `which`."""
    return Measure(source="pings", bad=which, time="tmstmp")


CURRENT = ~pl.col("withdrawn")
VERDICT = pl.col("verdict")
KEPT = VERDICT == "kept"
MISSING = pl.col("maybe_run").is_not_null()
SILENT_ROUTE = MISSING & ~pl.col("maybe_run") & (pl.col("route_pings") == 0)

MEASURES: dict[str, Measure] = {
    "no_label": Measure(
        source="runs", bad=pl.col("stops_expected") - pl.col("stops_labelled"), of=pl.col("stops_expected")
    ),
    "bracket_120": share_over("bracket_s", LONG_BRACKET_S),
    "bracket_600": share_over("bracket_s", GAP_BRACKET_S),
    "withdrawn": Measure(source="labels", bad=pl.col("withdrawn"), time="known_at", at="departed_at"),
    "pattern_gap": share_over("pattern_gap_s", UNCHECKED_S),
    "delay_median": share_over("delay_s", FAR_DELAY_S, worst_first=True),
    "delay_far": share_over("delay_s", FAR_DELAY_S, worst_first=True),
    "no_trip": Measure(source="runs", bad=pl.col("trip_id").is_null(), worst=pl.col("pings")),
    "missing": Measure(source="trips", bad=MISSING),
    "missing_maybe": Measure(source="trips", bad=MISSING & pl.col("maybe_run")),
    "missing_silent": Measure(source="trips", bad=SILENT_ROUTE),
    "missing_heard": Measure(source="trips", bad=MISSING & ~pl.col("maybe_run") & ~SILENT_ROUTE),
    "pings": Measure(
        source="pings",
        bad=pl.lit(1),
        time="tmstmp",
        worst=pl.col("gap_s"),
        order=(pl.col("worst"),),
    ),
    "silence": Measure(
        source="pings",
        bad=pl.when(pl.col("gap_s") > SILENCE_S).then("gap_s").otherwise(0),
        of=pl.col("gap_s"),
        time="silent_from",
        worst=pl.col("gap_s"),
    ),
    "dropped": set_aside(~KEPT & (VERDICT != "before_start")),
    **{
        f"dropped_{name}": set_aside(VERDICT.eq(name))
        for name in ("backward", "too_fast", "stale", "off_start", "no_pattern", "before_start")
    },
    "place": Measure(
        source="pings",
        bad=KEPT & (pl.col("place_error_ft") > FAR_FT),
        of=KEPT & pl.col("place_error_ft").is_not_null(),
        time="tmstmp",
        worst=pl.when(KEPT).then("place_error_ft"),
        order=(pl.col("worst"), pl.col("bad")),
    ),
}
MEDIANS = {"delay_median": "delay_s"}


@dataclass(frozen=True, kw_only=True)
class Shape:
    """A value to count into bins: over each edge and up to the next one, with an open bin at either end."""

    source: Source
    value: pl.Expr
    edges: tuple[float, ...]


MINUTE = 60
SHAPES: dict[str, Shape] = {
    "bracket": Shape(
        source="labels",
        value=pl.when(CURRENT).then("bracket_s"),
        edges=(15, 30, 45, 60, 90, 120, 180, 300, 600, 1200, 1800, 3600, 7200),
    ),
    "delay": Shape(
        source="labels",
        value=pl.when(CURRENT).then("delay_s"),
        edges=tuple(m * MINUTE for m in (-240, -120, -60, -30, -15, -5, -1, 1, 5, 15, 30, 60, 120, 240)),
    ),
    "pattern_gap": Shape(
        source="labels",
        value=pl.when(CURRENT).then("pattern_gap_s"),
        edges=tuple(m * MINUTE for m in (30, 65, 120, 240, 480, 720, 1440)),
    ),
    "withdrawn_after": Shape(
        source="labels",
        value=pl.when("withdrawn").then((pl.col("known_at") - pl.col("departed_at")).dt.total_milliseconds() / 1000),
        edges=tuple(m * MINUTE for m in (0, 1, 5, 15, 30, 60, 90, 120, 240)),
    ),
    "speed": Shape(source="pings", value=pl.col("speed_mph"), edges=(0, *range(5, 70, 5))),
    "gap": Shape(
        source="pings",
        value=pl.col("gap_s"),
        edges=(15, 25, 35, 45, 60, 90, 120, 300, 600, 1200, 1800, 3600, 7200),
    ),
    "place": Shape(
        source="pings",
        value=pl.when(KEPT).then("place_error_ft"),
        edges=(10, 25, 50, 100, 200, 300, 500, 1000, 2000, 5280, 10_560, 26_400, 52_800),
    ),
    "run_missing": Shape(
        source="runs",
        value=1 - pl.col("stops_labelled") / pl.when(pl.col("stops_expected") > 0).then("stops_expected"),
        edges=(0, 0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 0.99),
    ),
}


def rows_of(store: Store, day: date, source: Source) -> pl.LazyFrame:
    """A source's rows. `trips` is every trip scheduled that day: the missing ones, and those a run was matched to."""
    if source == "pings":
        silence = pl.duration(milliseconds=pl.col("gap_s") * 1000)
        return store.scan(day, "pings").with_columns((pl.col("tmstmp") - silence).alias("silent_from"))
    if source != "trips":
        return store.scan(day, source)
    matched = store.scan(day, "runs").drop_nulls("trip_id").unique(["rt", "trip_id", "stst"]).select("rt", "stst")
    return pl.concat([store.scan(day, "missing_trips"), matched], how="diagonal")


def hour_of(day: date, time: str) -> pl.Expr:
    """The hour of the service day a row is in, 25 being 01:00 the next morning."""
    if time == "stst":
        return pl.col("stst") // 3600
    start = pl.lit(stop_time_utc(day, 0), dtype=pl.Datetime("ms"))
    return (pl.col(time) - start).dt.total_milliseconds() // 3_600_000


def count_cells(store: Store, day: date) -> pl.DataFrame:
    """Every measure on `day`, by route and hour, by either, and over the whole day. Null is every route or hour."""
    found: list[pl.LazyFrame] = []
    kinds: set[tuple[Source, str]] = {(m.source, m.time) for m in MEASURES.values()}
    for source, time in sorted(kinds):
        mine = {name: m for name, m in MEASURES.items() if (m.source, m.time) == (source, time)}
        run = pl.lit(None, dtype=pl.UInt64) if source == "trips" else pl.struct("vid", "stst").hash()
        rows = rows_of(store, day, source).select(
            "rt",
            hour_of(day, time).cast(pl.Int32).alias("hour"),
            run.alias("run"),
            *[m.bad.cast(pl.Float32).alias(f"{name}/bad") for name, m in mine.items()],
            *[m.of.cast(pl.Float32).alias(f"{name}/of") for name, m in mine.items()],
            *[pl.col(MEDIANS[name]).alias(f"{name}/median") for name in mine if name in MEDIANS],
        )
        rows = rows.collect().lazy()
        for keys in (["rt", "hour"], ["rt"], ["hour"], []):
            counted = rows.group_by(keys or pl.lit(1).alias("all")).agg(
                pl.col("run").drop_nulls().n_unique().cast(pl.Int32).alias("runs"),
                pl.col("^.*/(bad|of)$").cast(pl.Float64).sum(),
                pl.col("^.*/median$").median(),
            )
            for name in mine:
                found.append(
                    counted.filter(pl.col(f"{name}/of") > 0).select(
                        pl.lit(name).alias("measure"),
                        *[pl.col(k) if k in keys else pl.lit(None, dtype=t).alias(k) for k, t in KEYS.items()],
                        pl.col(f"{name}/bad").alias("bad"),
                        pl.col(f"{name}/of").alias("of"),
                        "runs" if source != "trips" else pl.col(f"{name}/of").cast(pl.Int32).alias("runs"),
                        (pl.col(f"{name}/median") if name in MEDIANS else pl.lit(None, dtype=pl.Float64)).alias(
                            "value"
                        ),
                    )
                )
    return pl.concat(pl.collect_all(found))


KEYS = {"rt": pl.String(), "hour": pl.Int32()}


def count_shapes(store: Store, day: date) -> pl.DataFrame:
    """How many of each shape's values are in each bin, by route and for every route. Bin -1 is those with no value."""
    found: list[pl.DataFrame] = []
    for name, shape in SHAPES.items():
        value = shape.value.alias("value")
        rows = rows_of(store, day, shape.source).select("rt", value).with_columns(bin_of(shape).alias("bin"))
        by_route = rows.group_by("rt", "bin").agg(pl.len().cast(pl.Int64).alias("count")).collect()
        whole = by_route.group_by("bin").agg(pl.col("count").sum()).with_columns(pl.lit(None, pl.String).alias("rt"))
        found += [f.select(pl.lit(name).alias("shape"), "rt", "bin", "count") for f in (by_route, whole)]
    return pl.concat(found)


def bin_of(shape: Shape) -> pl.Expr:
    """The number of edges `value` is over, or -1 without one."""
    over = pl.sum_horizontal([(pl.col("value") > edge).cast(pl.Int32) for edge in shape.edges])
    return pl.when(pl.col("value").is_null()).then(-1).otherwise(over).cast(pl.Int32)


SUMMARIES: dict[str, Callable[[Store, date], pl.DataFrame]] = {"cells": count_cells, "shapes": count_shapes}
working = Lock()


def summary(store: Store, day: date, kind: str) -> pl.LazyFrame:
    """The day's `cells` or `shapes`, worked out the first time and read from disk after it."""
    folder = store.data_dir / "health"
    path = folder / f"{day}.{kind}.{store.manifest(day)['exported_at']}-{VERSION}.parquet"
    if not path.exists():
        with working:
            if not path.exists():
                folder.mkdir(exist_ok=True)
                write(SUMMARIES[kind](store, day), path)
                for old in set(folder.glob(f"{day}.{kind}.*.parquet")) - {path}:
                    old.unlink(missing_ok=True)
    return pl.scan_parquet(path)


def write(frame: pl.DataFrame, path: Path) -> None:
    """Write `frame` under another name and rename it, so nobody reads half a file."""
    partial = path.with_suffix(f".{os.getpid()}.partial")
    frame.write_parquet(partial)
    partial.replace(path)


def kind_of(day: date) -> str:
    """Which days a day is like: the timetable has one for weekdays, one for Saturdays and one for Sundays."""
    return {5: "Saturday", 6: "Sunday"}.get(day.weekday(), "weekday")


def all_cells(store: Store, *wanted: pl.Expr) -> pl.DataFrame:
    """Every measure's cells on every finished day that are `wanted`, each with its `kind` of day."""
    days = store.days()
    if not days:
        raise NotExported("no day is exported")
    each = [
        summary(store, day, "cells").with_columns(pl.lit(day).alias("day"), pl.lit(kind_of(day)).alias("kind"))
        for day in days
    ]
    return pl.concat(each).filter(*wanted).collect()


def cells(every: pl.DataFrame, measure: str) -> pl.DataFrame:
    """A measure's cells, with `value`, and the `trips` scheduled in each. One with trips alone has no runs."""
    if measure not in MEASURES:
        raise HTTPException(404, f"no measure {measure}")
    keys = ["day", "rt", "hour"]
    scheduled = every.filter(pl.col("measure") == "missing").select(*keys, pl.col("of").cast(pl.Int32).alias("trips"))
    mine = every.filter(pl.col("measure") == measure).drop("measure")
    if measure == "pings":
        mine = against_normal(mine)
    return mine.join(scheduled, on=keys, how="full", coalesce=True, nulls_equal=True).with_columns(
        pl.coalesce("value", pl.when(pl.col("of") > 0).then(pl.col("bad") / pl.col("of"))).alias("value"),
        pl.col("runs").fill_null(0),
    )


def against_normal(pings: pl.DataFrame) -> pl.DataFrame:
    """Ping counts with `of` as what is normal: for each hour, the middle count of the other days of the same kind.

    Hours that had none aren't part of the middle, so an outage doesn't lower it, and an hour is only expected when
    half of the other days had it. A whole day's normal is the sum of its hours', so a day cut short looks short.
    """
    hourly = pings.drop_nulls("hour")
    place = ["kind", "rt", "hour"]
    days = pings.select("kind", "day").unique()
    pairs = days.join(hourly.select(*place, other="day", count="bad", heard="runs"), on="kind").filter(
        pl.col("day") != pl.col("other")
    )
    others = days.join(days.select("kind", other="day"), on="kind").filter(pl.col("day") != pl.col("other"))
    others = others.group_by("day").agg(pl.len().alias("others"))
    normal = (
        pairs.group_by("day", *place)
        .agg(pl.col("count", "heard").median(), pl.len().alias("seen"))
        .join(others, on="day")
        .filter(pl.col("seen") * 2 >= pl.col("others"))
        .select("day", *place, normal="count", heard=pl.col("heard").cast(pl.Int32))
    )
    keys = ["day", *place]
    by_hour = hourly.join(normal, on=keys, how="full", coalesce=True, nulls_equal=True).with_columns(
        pl.col("bad").fill_null(0), pl.max_horizontal("runs", "heard").alias("runs")
    )
    whole = (
        by_hour.group_by("day", "kind", "rt")
        .agg(pl.col("bad").sum(), pl.col("normal").sum())
        .join(pings.filter(pl.col("hour").is_null()).select("day", "rt", "runs"), on=["day", "rt"], nulls_equal=True)
        .with_columns(pl.lit(None, dtype=pl.Int32).alias("hour"))
    )
    columns = ["day", "kind", "rt", "hour", "bad", pl.col("normal").alias("of"), "runs"]
    return pl.concat([by_hour.select(columns), whole.select(columns)]).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("value")
    )


def of_route(rt: str | None) -> pl.Expr:
    """The rows for `rt`, or those that sum up every route."""
    return pl.col("rt").is_null() if rt is None else pl.col("rt") == rt


def calendar(store: Store) -> list[date]:
    """Every date from the first exported day to the last, with the ones that aren't exported."""
    days = store.days()
    return [days[-1] + timedelta(days=n) for n in range((days[0] - days[-1]).days + 1)] if days else []


@router.get("/overview")
def overview(store: StoreDep, rt: str | None = None) -> Json:
    """Every measure on every day, over the whole day, for one route or all of them."""
    exported = set(store.days())
    figures = []
    every = all_cells(store, of_route(rt))
    for name in MEASURES:
        whole = cells(every, name).filter(pl.col("hour").is_null()).drop_nulls("kind")
        figures += json_rows(whole.select(pl.lit(name).alias("measure"), "day", "bad", "of", "value", "runs"))
    return {
        "days": [{"day": str(d), "kind": kind_of(d), "exported": d in exported} for d in calendar(store)],
        "figures": figures,
    }


def ranked(found: pl.DataFrame, measure: str) -> list[str]:
    """The routes, worst first, each judged by the low end of what its runs can tell: see `CAUTION`."""
    total = found.group_by("rt").agg(
        pl.col("bad", "of", "runs").sum(),
        ((pl.col("value").abs() * pl.col("runs")).sum() / pl.col("runs").sum()).alias("size"),
    )
    runs = pl.col("runs").clip(lower_bound=1)
    share = (1 - pl.col("bad") / pl.col("of") if measure == "pings" else pl.col("bad") / pl.col("of")).clip(0, 1)
    if measure in MEDIANS:
        badness = pl.col("size") * runs / (runs + 10)
    else:
        z2 = CAUTION**2
        middle = share + z2 / (2 * runs)
        spread = CAUTION * (share * (1 - share) / runs + z2 / (4 * runs**2)).sqrt()
        badness = (middle - spread) / (1 + z2 / runs)
    order = total.with_columns(badness.fill_nan(None).alias("badness"))
    return order.sort("badness", *route_order(), descending=[True, False, False], nulls_last=True)["rt"].to_list()


@router.get("/grid")
def grid(store: StoreDep, measure: str, by: By, day: date | None = None, rt: str | None = None) -> Json:
    """A heatmap: its rows and columns in order, and its cells, those with a null `column` summing up their row.

    `day-hour` is for one route or all, `route-hour` for one `day`, and `route-day` for every day.
    """
    every = cells(all_cells(store), measure)
    if by == "day-hour":
        found = every.filter(of_route(rt)).with_columns(
            pl.col("day").cast(pl.String).alias("row"), pl.col("hour").cast(pl.String).alias("column")
        )
        rows = [str(d) for d in calendar(store)]
    elif by == "route-hour":
        if day is None:
            raise HTTPException(422, "route-hour needs a day")
        store.manifest(day)
        found = every.filter(pl.col("day") == day, pl.col("rt").is_not_null()).with_columns(
            pl.col("rt").alias("row"), pl.col("hour").cast(pl.String).alias("column")
        )
        rows = ranked(found.filter(pl.col("hour").is_null()), measure)
    else:
        found = every.filter(pl.col("hour").is_null(), pl.col("rt").is_not_null()).with_columns(
            pl.col("rt").alias("row"), pl.col("day").cast(pl.String).alias("column")
        )
        rows = ranked(found, measure)
    hours = found.filter(pl.col("runs") > 0)["hour"].drop_nulls()
    columns = (
        [str(d) for d in calendar(store)]
        if by == "route-day"
        else [str(h) for h in range(int(str(hours.min())), int(str(hours.max())) + 1)]
        if hours.len()
        else []
    )
    return {
        "measure": measure,
        "by": by,
        "rows": rows,
        "columns": columns,
        "cells": json_rows(found.select("row", "column", "bad", "of", "value", "runs", "trips")),
    }


@router.get("/runs")
def runs(store: StoreDep, measure: str, day: date, hour: int | None = None, rt: str | None = None) -> Json:
    """What is behind a cell, worst first: runs, or the trips that no run was matched to.

    `total` counts them all, and `rows` holds the first `MOST_RUNS`. A run has its `bad` and `of`, its `worst` value
    and the time `at` which it was.
    """
    if measure not in MEASURES:
        raise HTTPException(404, f"no measure {measure}")
    chosen = MEASURES[measure]
    wanted = [] if rt is None else [pl.col("rt") == rt]
    if hour is not None:
        wanted.append(hour_of(day, chosen.time) == hour)
    rows = rows_of(store, day, chosen.source).filter(*wanted)
    if chosen.source == "trips":
        return {"measure": measure} | missing_trips(store, day, rows.filter(chosen.bad))
    at = pl.col("first_ping" if chosen.source == "runs" else chosen.at or chosen.time)
    found = (
        rows.select(
            "rt",
            "vid",
            "stst",
            chosen.bad.cast(pl.Float64).alias("bad"),
            chosen.of.cast(pl.Float64).alias("of"),
            chosen.worst.cast(pl.Float64).alias("worst"),
            at.alias("at"),
        )
        .group_by("rt", "vid", "stst")
        .agg(
            pl.col("bad", "of").sum(),
            pl.col("worst").get(pl.col("worst").abs().fill_null(-1).arg_max()),
            pl.col("at").get(pl.when(pl.col("bad") > 0).then(pl.col("worst").abs().fill_null(0)).arg_max()),
        )
        .filter(pl.col("bad") > 0)
        .sort(*chosen.order, "vid", "stst", descending=[*[True] * len(chosen.order), False, False], nulls_last=True)
        .collect()
    )
    return {"measure": measure, "total": found.height, "rows": json_rows(found.head(MOST_RUNS))}


def missing_trips(store: Store, day: date, trips: pl.LazyFrame) -> Json:
    """Trips with no run, the ones that most likely didn't run first, each with the run that may have been it.

    `at` is when the trip was due to start, or the nearest time to it that the run was heard.
    """
    tripless = (
        store.scan(day, "runs")
        .filter(pl.col("trip_id").is_null())
        .select("rt", "vid", "first_ping", "last_ping", run_stst="stst")
    )
    near = (pl.col("stst") - pl.col("run_stst")).is_between(0, NEAR_SECONDS)
    may_be = (
        trips.join(tripless, on="rt").filter(near).sort("run_stst", "vid").unique("trip_id", keep="last").select(
            "trip_id", "vid", "run_stst", "first_ping", "last_ping"
        )
    )  # fmt: skip
    found = (
        trips.join(may_be, on="trip_id", how="left")
        .with_columns(at=pl.col("starts_at").clip("first_ping", "last_ping"))
        .select("rt", "trip_id", "pid", "stst", "stops", "maybe_run", "route_pings", "vid", "run_stst", "at")
        .sort("maybe_run", pl.col("route_pings") == 0, "at", "rt", "trip_id")
        .collect()
    )
    return {"total": found.height, "rows": json_rows(found.head(MOST_RUNS))}


@router.get("/shape")
def shape(store: StoreDep, name: str, day: date, rt: str | None = None) -> Json:
    """How one value is spread over a day, with its least and greatest and whose they are.

    A bin holds the values over its lower edge, up to its upper one. `usual` is the count it would have with the
    middle share of the other days of the same kind, and null when there are none.
    """
    if name not in SHAPES:
        raise HTTPException(404, f"no shape {name}")
    chosen = SHAPES[name]
    mine = (pl.col("shape") == name, of_route(rt))
    today = dict(summary(store, day, "shapes").filter(*mine).select("bin", "count").collect().iter_rows())
    without = today.pop(-1, 0)
    count = sum(today.values())
    others = [d for d in store.days() if d != day and kind_of(d) == kind_of(day)]
    bins = range(len(chosen.edges) + 1)
    usual: dict[int, float] = {}
    if others:
        frames = [
            summary(store, d, "shapes").filter(*mine, pl.col("bin") >= 0).with_columns(pl.lit(d).alias("day"))
            for d in others
        ]
        shares = pl.concat(frames).with_columns(share=pl.col("count") / pl.col("count").sum().over("day")).collect()
        with_values = shares["day"].n_unique()
        for (at,), rows in shares.group_by("bin"):
            padded = pl.Series([*rows["share"], *[0.0] * (with_values - rows.height)])
            usual[int(str(at))] = float(str(padded.median())) * count
    route = [] if rt is None else [pl.col("rt") == rt]
    values = (
        rows_of(store, day, chosen.source)
        .filter(*route)
        .select("rt", "vid", "stst", chosen.value.cast(pl.Float64).alias("value"))
        .drop_nulls("value")
    )
    least, most = pl.collect_all([values.bottom_k(1, by="value"), values.top_k(1, by="value")])
    return {
        "name": name,
        "edges": list(chosen.edges),
        "bins": [{"count": today.get(n, 0), "usual": usual.get(n, 0.0) if usual else None} for n in bins],
        "count": count,
        "without": without,
        "others": len(others),
        "least": next(iter(json_rows(least)), None),
        "most": next(iter(json_rows(most)), None),
    }
