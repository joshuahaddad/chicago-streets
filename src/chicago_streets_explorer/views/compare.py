"""Compare: how the same trip, stop, pattern or bus behaves across days."""

import math
from datetime import date
from functools import lru_cache
from typing import Any

import polars as pl
from fastapi import APIRouter, Response

from chicago_streets_explorer.responses import arrow_response, json_rows
from chicago_streets_explorer.shared import route_order, routes_by_pid
from chicago_streets_explorer.store import NotExported, Store, StoreDep
from chicago_streets_explorer.views.timespace import day_holes, day_start, on_pattern, stops_of

router = APIRouter(prefix="/api/compare")

DAY_RUN = ["day", "vid", "stst"]
# A departure interpolated across more than this could be off by minutes, too much for a travel time.
SURE_BRACKET_S = 120
# The first and last stops lose many labels, so travel time is between the outermost stops nearly every run has.
NEARLY_ALWAYS = 0.9
# Two patterns run the same road between two stops when their lengths between them differ by less than this.
SAME_ROAD = 0.02
SEGMENTS = 24
LONG_SILENCE_S = 600
# Two pings of a bus on two runs this close in time say whether it was in two places.
CLOSE_S = 120

type Json = dict[str, Any]


def exports(store: Store) -> tuple[tuple[date, float], ...]:
    """The finished days and when each was exported, which change when an export is run again."""
    return tuple((day, store.manifest(day)["exported_at"]) for day in store.days())


@router.get("/days")
def days(store: StoreDep) -> list[Json]:
    """Each finished day's kind, schedule and holes, oldest first.

    `schedule` is how most of its trip ids begin, which changes when CTA starts a new schedule. `first_ping` and
    `last_ping` show a day whose recording began late or ended early.
    """
    found: list[Json] = []
    for day in reversed(store.days()):
        runs = store.scan(day, "runs")
        row = json_rows(
            runs.select(
                pl.len().alias("runs"),
                pl.col("first_ping").min(),
                pl.col("last_ping").max(),
                pl.col("trip_id").str.slice(0, 3).drop_nulls().mode().sort().first().alias("schedule"),
            ).collect()
        )[0]
        kind = {5: "saturday", 6: "sunday"}.get(day.weekday(), "weekday")
        found.append({"day": str(day), "kind": kind, **row, "holes": day_holes(store, day)})
    return found


@router.get("/patterns")
def patterns(store: StoreDep, rt: str | None = None) -> list[Json]:
    """Every pattern that ran, over all days, most runs first."""
    on_route = [] if rt is None else [pl.col("rt") == rt]
    ran = (
        store.scan_days("runs")
        .filter(*on_route)
        .select("day", "rt", pl.col("pids").alias("pid"))
        .explode("pid")
        .group_by("rt", "pid")
        .agg(pl.len().alias("runs"), pl.col("day").n_unique().alias("days"), pl.col("day").max().alias("last_day"))
    )
    newest = store.shared("pattern_versions").sort("version").unique("pid", keep="last")
    ends = (
        stops_of(store, newest)
        .group_by("pid")
        .agg(
            pl.col("stpnm").sort_by("seq").first().alias("first_stop"),
            pl.col("stpnm").sort_by("seq").last().alias("last_stop"),
        )
    )
    found = ran.join(newest.select("pid", "rtdir", "ln"), on="pid").join(ends, on="pid")
    return json_rows(found.sort(pl.col("runs") * -1, *route_order(), "pid").collect())


def route_across_days(store: Store, pid: int, rt: str | None) -> str:
    """The route asked for, or else the one that ran the pattern."""
    if rt is not None:
        return rt
    found = routes_by_pid(store, None).filter(pl.col("pid") == pid).sort(route_order()).collect()
    if found.is_empty():
        raise NotExported(f"nothing ran on pattern {pid}")
    return found["rt"][0]


@lru_cache(maxsize=4)
def passes(store: Store, pid: int, rt: str, _exports: tuple[tuple[date, float], ...]) -> pl.DataFrame:
    """Every labelled departure of the route's buses from the chosen pattern's stops, on every day.

    `place` is the stop's index on the chosen pattern, `feet` its distance along the bus's own. CTA gives the same
    road a new pattern with a new schedule, so runs on the route's other patterns are included.
    """
    versions = store.shared("pattern_versions").sort("version")
    chosen = stops_of(store, versions.filter(pl.col("pid") == pid).tail(1).select("pid", "version"))
    places = on_pattern(stops_of(store, versions.select("pid", "version")), chosen)
    return (
        store.scan_days("labels")
        .filter(pl.col("rt") == rt, ~pl.col("withdrawn"))
        .join(
            places.select("pid", "version", "stpid", "visit", "place", pl.col("pdist").alias("feet")),
            on=["pid", "version", "stpid", "visit"],
        )
        .select(*DAY_RUN, "pid", "place", "feet", "arrived_at", "departed_at", "scheduled_at", "bracket_s")
        .sort(*DAY_RUN, "place")
        .collect()
    )


def all_passes(store: Store, pid: int, rt: str) -> pl.DataFrame:
    """`passes` of the present exports."""
    return passes(store, pid, rt, exports(store))


def chosen_stops(store: Store, pid: int) -> pl.DataFrame:
    """The stops of the pattern's newest version, in order. Raises NotExported when it isn't stored."""
    versions = store.shared("pattern_versions").filter(pl.col("pid") == pid).sort("version").tail(1)
    stops = stops_of(store, versions.select("pid", "version")).sort("seq").collect()
    if stops.is_empty():
        raise NotExported(f"pattern {pid} isn't stored")
    return stops


def usual_ends(found: pl.DataFrame, pid: int) -> tuple[int, int]:
    """The outermost two stops that nearly every run of the pattern has a sure departure from."""
    sure = found.filter(pl.col("pid") == pid, pl.col("bracket_s") <= SURE_BRACKET_S)
    counts = sure.group_by("place").len().filter(pl.col("len") >= NEARLY_ALWAYS * pl.col("len").max())
    if counts.height < 2:
        raise NotExported(f"pattern {pid} has no two stops where most of its runs are timed")
    return counts.select(pl.col("place").min()).item(), counts.select(pl.col("place").max()).item()


def between(found: pl.DataFrame, places: list[int], stops: pl.DataFrame) -> pl.DataFrame:
    """Each run's time from each of `places` to the next, where both departures are sure and the road is the same.

    `leg` is the index of the first of the two in `places`. A run that misses one of them has no row for the leg.
    """
    ends = pl.DataFrame({"place": places}, schema={"place": pl.Int32}).with_row_index("leg")
    length = [b - a for a, b in zip(stops["pdist"].gather(places), stops["pdist"].gather(places[1:]), strict=False)]
    return (
        found.join(ends, on="place")
        .filter(pl.col("bracket_s") <= SURE_BRACKET_S)
        .sort(*DAY_RUN, "leg")
        .with_columns(
            pl.col("leg").shift(-1).over(DAY_RUN).alias("next"),
            (pl.col("feet").shift(-1).over(DAY_RUN) - pl.col("feet")).alias("length"),
            ((pl.col("departed_at").shift(-1).over(DAY_RUN) - pl.col("departed_at")).dt.total_milliseconds() / 1000)
            .cast(pl.Float32)
            .alias("took_s"),
            ((pl.col("scheduled_at").shift(-1).over(DAY_RUN) - pl.col("scheduled_at")).dt.total_seconds())
            .cast(pl.Float32)
            .alias("scheduled_s"),
        )
        .filter(pl.col("next") == pl.col("leg") + 1, pl.col("took_s") > 0)
        .join(pl.DataFrame({"feet_there": length}).with_row_index("leg"), on="leg")
        .filter((pl.col("length") - pl.col("feet_there")).abs() <= SAME_ROAD * pl.col("feet_there"))
    )


def segment_places(stops: pl.DataFrame, first: int, last: int) -> list[int]:
    """Stops that cut the road from `first` to `last` into about SEGMENTS pieces of much the same length."""
    pdist = stops["pdist"].to_list()
    step = (pdist[last] - pdist[first]) / SEGMENTS
    cuts = [first]
    for place in range(first + 1, last):
        if pdist[place] - pdist[cuts[-1]] >= step and pdist[last] - pdist[place] >= step / 2:
            cuts.append(place)
    return [*cuts, last]


@router.get("/pattern/{pid}")
def pattern(pid: int, store: StoreDep, rt: str | None = None) -> Json:
    """The road the pattern's travel times are over, and the patterns whose buses ran it.

    `from_place` and `to_place` are the stops the travel time is between, and `cuts` the stops between segments, all
    indexes into `stops`.
    """
    route = route_across_days(store, pid, rt)
    stops = chosen_stops(store, pid)
    found = all_passes(store, pid, route)
    first, last = usual_ends(found, pid)
    whole = between(found, [first, last], stops)
    ran = found.group_by("pid").agg(pl.struct(DAY_RUN).n_unique().alias("runs"), pl.col("day").min().alias("first_day"))
    timed = whole.group_by("pid").agg(pl.len().alias("timed"), pl.col("day").max().alias("last_day"))
    versions = store.shared("pattern_versions").filter(pl.col("pid") == pid).sort("version").tail(1)
    return {
        "rt": route,
        "pid": pid,
        **json_rows(versions.select("rtdir", "ln").collect())[0],
        "from_place": first,
        "to_place": last,
        "cuts": segment_places(stops, first, last),
        "stops": json_rows(stops.select("stpid", "stpnm", "pdist")),
        "patterns": json_rows(timed.join(ran, on="pid").sort("timed", "pid", descending=[True, False])),
        "runs": found.filter(pl.col("pid") == pid).select(pl.struct(DAY_RUN).n_unique()).item(),
    }


@router.get("/pattern/{pid}/runs")
def pattern_runs(pid: int, store: StoreDep, rt: str | None = None) -> Response:
    """Each run's travel time over the pattern's usual ends, with the timetable's."""
    found = all_passes(store, pid, route_across_days(store, pid, rt))
    whole = between(found, list(usual_ends(found, pid)), chosen_stops(store, pid))
    return arrow_response(whole.select(*DAY_RUN, "pid", pl.col("departed_at").alias("left"), "took_s", "scheduled_s"))


@router.get("/pattern/{pid}/legs")
def pattern_legs(pid: int, store: StoreDep, rt: str | None = None) -> Response:
    """Each run's time over each segment of the pattern, by when it entered it."""
    found = all_passes(store, pid, route_across_days(store, pid, rt))
    stops = chosen_stops(store, pid)
    legs = between(found, segment_places(stops, *usual_ends(found, pid)), stops)
    return arrow_response(legs.select(*DAY_RUN, "leg", pl.col("departed_at").alias("left"), "took_s"))


@router.get("/trips/{pid}")
def trips(pid: int, store: StoreDep, rt: str | None = None) -> list[Json]:
    """The pattern's trips by scheduled start, with how far their travel times spread over the days."""
    found = all_passes(store, pid, route_across_days(store, pid, rt))
    whole = between(found, list(usual_ends(found, pid)), chosen_stops(store, pid)).filter(pl.col("pid") == pid)
    return json_rows(
        whole.group_by("stst")
        .agg(
            pl.len().alias("runs"),
            pl.col("day").n_unique().alias("days"),
            pl.col("day").sort().alias("which"),
            pl.col("took_s").median().alias("median_s"),
            (pl.col("took_s").max() - pl.col("took_s").min()).alias("spread_s"),
        )
        .sort("stst")
        .with_columns(pl.col("which").list.eval(pl.element().dt.to_string("%Y-%m-%d")))
    )


@router.get("/trip/{pid}/{stst}")
def trip(pid: int, stst: int, store: StoreDep, rt: str | None = None) -> Response:
    """Every day's departures of the trip that starts at `stst` on the pattern, by run and stop.

    `due_s` is the timetable's seconds from the start to the stop. The same start can have another timetable on another
    day, and only days with the same `due_s` are the same trip.
    """
    found = all_passes(store, pid, route_across_days(store, pid, rt)).filter(
        pl.col("pid") == pid, pl.col("stst") == stst
    )
    if found.is_empty():
        raise NotExported(f"nothing ran on pattern {pid} at {stst}")
    starts = pl.DataFrame({"day": found["day"].unique()}).with_columns(
        pl.col("day").map_elements(day_start, return_dtype=pl.Datetime("ms")).alias("start")
    )
    rows = found.join(starts, on="day").with_columns(
        ((pl.col("scheduled_at") - pl.col("start")).dt.total_seconds() - stst).cast(pl.Int32).alias("due_s")
    )
    return arrow_response(
        rows.select(*DAY_RUN, "place", "arrived_at", "departed_at", "due_s", "bracket_s").sort(*DAY_RUN, "place")
    )


@router.get("/stop/{stpid}")
def stop(stpid: str, store: StoreDep, rt: str | None = None) -> Json:
    """The stop, and the routes that left it, busiest first."""
    points = store.shared("pattern_points").filter(pl.col("stpid") == stpid)
    names = points.sort("version").select("stpnm").tail(1).collect()
    if names.is_empty():
        raise NotExported(f"no stop {stpid}")
    through = routes_by_pid(store, None).join(points.select("pid").unique(), on="pid", how="semi")
    routes = through.select("rt").unique().collect()["rt"]
    counts = (
        store.scan_days("labels")
        .filter(pl.col("rt").is_in(routes.implode()), pl.col("stpid") == stpid, ~pl.col("withdrawn"))
        .group_by("rt")
        .agg(pl.len().alias("departures"))
        .sort(pl.col("departures") * -1, *route_order())
    ).collect()
    if counts.is_empty():
        raise NotExported(f"no departures from stop {stpid}")
    return {
        "stpid": stpid,
        "stpnm": names.item(),
        "routes": json_rows(counts),
        "rt": rt if rt in counts["rt"] else counts["rt"][0],
    }


@router.get("/stop/{stpid}/departures")
def stop_departures(stpid: str, rt: str, store: StoreDep) -> Response:
    """Every departure of one route from the stop, on every day, in order."""
    rows = (
        store.scan_days("labels")
        .filter(pl.col("rt") == rt, pl.col("stpid") == stpid, ~pl.col("withdrawn"))
        .select(*DAY_RUN, "pid", pl.col("departed_at").alias("left"), "scheduled_at", "delay_s", "bracket_s")
        .sort("day", "left")
    )
    return arrow_response(rows.collect())


@router.get("/buses")
def buses(store: StoreDep) -> list[Json]:
    """Every bus, with its days, runs and how often a run of it began before the one before it had ended."""
    ordered = store.scan_days("runs").select("day", "rt", "vid", "first_ping", "last_ping").sort("vid", "first_ping")
    late = (pl.col("last_ping").cum_max().shift().over("vid") - pl.col("first_ping")).dt.total_seconds()
    found = (
        ordered.with_columns(late.alias("over_s"))
        .group_by("vid")
        .agg(
            pl.col("day").n_unique().alias("days"),
            pl.len().alias("runs"),
            pl.col("rt").n_unique().alias("routes"),
            (pl.col("over_s") > 0).sum().alias("overlaps"),
            pl.col("over_s").filter(pl.col("over_s") > 0).max().alias("longest_overlap_s"),
        )
        .sort(pl.col("overlaps") * -1, "vid")
    )
    return json_rows(found.collect())


def mph(lat: str, lon: str, seconds: pl.Expr) -> pl.Expr:
    """The speed from the row before to this one, straight across the ground."""
    north = (pl.col(lat) - pl.col(lat).shift()) * 364_000
    east = (pl.col(lon) - pl.col(lon).shift()) * 364_000 * math.cos(math.radians(41.88))
    return (north**2 + east**2).sqrt() / seconds * 3600 / 5280


@router.get("/bus/{vid}")
def bus(vid: str, store: StoreDep) -> Json:
    """What one bus did on every day: its runs, the silences inside them, and any sign of it in two places.

    `silences` are 10 minutes or more between two pings of one run. `jumps` are two pings on different runs within two
    minutes that are too far apart to drive at 100 mph.
    """
    runs = store.scan_days("runs").filter(pl.col("vid") == vid).sort("first_ping").collect()
    if runs.is_empty():
        raise NotExported(f"no bus {vid}")
    routes = runs.explode("rts")["rts"].unique()
    pings = (
        store.scan_days("pings")
        .filter(pl.col("rt").is_in(routes.implode()), pl.col("vid") == vid)
        .select("day", "stst", "tmstmp", "gap_s", "lat", "lon")
        .sort("tmstmp")
        .collect()
    )
    silences = pings.filter(pl.col("gap_s") >= LONG_SILENCE_S).select(
        "day",
        "stst",
        (pl.col("tmstmp") - pl.duration(seconds=pl.col("gap_s"))).alias("from"),
        pl.col("tmstmp").alias("to"),
    )
    apart = pl.col("tmstmp").diff().dt.total_milliseconds() / 1000
    jumps = (
        pings.with_columns(apart.alias("apart_s"), mph("lat", "lon", apart).alias("mph"))
        .with_columns(pl.col("stst").shift().alias("from_stst"))
        .filter(pl.col("stst") != pl.col("from_stst"), pl.col("apart_s").is_between(1, CLOSE_S), pl.col("mph") > 100)
        .select("day", "stst", "from_stst", pl.col("tmstmp").alias("at"), "mph")
    )
    columns = ["day", "rt", "stst", "pids", "des", "tablockid", "trip_id", "first_ping", "last_ping", "pings"]
    return {
        "vid": vid,
        "runs": json_rows(runs.select(*columns, "stops_expected", "stops_labelled", "median_delay_s")),
        "silences": json_rows(silences),
        "jumps": json_rows(jumps),
    }
