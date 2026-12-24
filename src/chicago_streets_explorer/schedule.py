"""The GTFS side of a service day: each run's trip, its stops' times as UTC, and the trips no run was matched to.

CTA's feed files a trip that starts after midnight under the next date, and Bus Tracker keeps it on the day
before (note 0009). So a run's trip is on the run's day or on the next date, and its times count from that date.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import polars as pl
import psycopg

from chicago_streets.ingest.gtfs.schedule import (
    BUS_ROUTE_TYPE,
    DAY_SECONDS,
    NEAR_SECONDS,
    Starts,
    feed_in_force,
    stop_time_utc,
    trip_starts,
)

# Bus Tracker's service day starts at 03:00: a trip filed before it runs as the day before's. In December 2026 only
# two things cross this line: a route whose pattern starts 90 s before its 03:00 trip, and one trip at 27:40. Both
# are found by their match.
DAY_STARTS = 3 * 3600

NEWEST_FEED = "SELECT feed_id FROM run_trip WHERE stsd = %s ORDER BY known_at DESC, feed_id LIMIT 1"
RUN_TRIPS = "SELECT rt, stst, pid, trip_id FROM run_trip WHERE stsd = $1 AND feed_id = $2"
STOP_TIMES = """
    SELECT trip_id, stop_id, stop_sequence, departure_time FROM gtfs_stop_times
    WHERE feed_id = $2 AND trip_id IN (SELECT trip_id FROM run_trip WHERE stsd = $1 AND feed_id = $2)
"""
BUS_ROUTES = "SELECT route_id FROM gtfs_routes WHERE feed_id = %s AND route_type = %s"
TRIPS = """
    SELECT t.trip_id, t.shape_id, t.block_id, min(s.departure_time), max(s.departure_time), count(*)
    FROM gtfs_trips t JOIN gtfs_stop_times s USING (feed_id, trip_id)
    WHERE t.feed_id = %s AND t.trip_id = ANY(%s) GROUP BY t.trip_id, t.shape_id, t.block_id
"""
# Postgres picks a hash join over every stop time for `trip_starts`; a lookup a trip takes half as long.
LOOK_UP_TRIPS = "SET LOCAL enable_hashjoin = off; SET LOCAL enable_mergejoin = off; SET LOCAL jit = off"
TIME = pl.Datetime("us")
MISSING_SCHEMA = {
    "rt": pl.String,
    "trip_id": pl.String,
    "feed_id": pl.String,
    "service_date": pl.Date,
    "pid": pl.Int32,
    "block_id": pl.String,
    "stst": pl.Int32,
    "starts_at": TIME,
    "ends_at": TIME,
    "stops": pl.Int32,
}


@dataclass(frozen=True, kw_only=True)
class Schedule:
    """A service day's trips in one feed: `run_trips` as `run_trip` has them, `stop_times` with each `visit`."""

    feed_id: str | None
    newest: bool
    run_trips: pl.DataFrame
    stop_times: pl.DataFrame


def read_schedule(conn: psycopg.Connection, url: str, day: date) -> Schedule:
    """The day's `run_trip` rows in the newest feed they were built with, and those trips' stop times."""
    row = conn.execute(NEWEST_FEED, (day,)).fetchone()
    feed_id = None if row is None else row[0]
    options = {"parameters": (day, feed_id or "")}
    return Schedule(
        feed_id=feed_id,
        newest=feed_id == feed_in_force(conn, observed_at=datetime.max, service_date=day),
        run_trips=pl.read_database_uri(RUN_TRIPS, url, engine="adbc", execute_options=options),
        stop_times=with_visits(pl.read_database_uri(STOP_TIMES, url, engine="adbc", execute_options=options)),
    )


def with_visits(stop_times: pl.DataFrame) -> pl.DataFrame:
    """`stop_times` in trip order with `visit`, the count of the trip's stops at that stop so far, from 1."""
    return stop_times.sort("trip_id", "stop_sequence").with_columns(
        pl.int_range(1, pl.len() + 1).over("trip_id", "stop_id").cast(pl.Int16).alias("visit")
    )


def day_base(day: date, *, starts_at: str = "first_departure", stst: str = "stst") -> pl.Expr:
    """The UTC start of the date a run's trip is filed under: the run's `day`, or the next one.

    A trip never starts before the run it is matched to (note 0009), so one that seems to is on the next date.
    """
    return (
        pl.when(pl.col(starts_at) < pl.col(stst))
        .then(pl.lit(stop_time_utc(day + timedelta(days=1), 0), dtype=TIME))
        .when(pl.col(starts_at).is_not_null())
        .then(pl.lit(stop_time_utc(day, 0), dtype=TIME))
    )


def pick_run_trips(run_pids: pl.DataFrame, run_trips: pl.DataFrame) -> pl.DataFrame:
    """The trip of each pid a run reported, `(vid, stst, pid, rt, pings, trip_id)`, the most reported pid first.

    A pid with no trip of its own, such as a detour the run changed to, takes the one of the run's most reported pid
    that has one on the same route. A run can report two routes, and then each has its own trip.
    """
    own = run_pids.join(run_trips, on=["rt", "stst", "pid"], how="left").sort(
        ["vid", "stst", "pings", "pid"], descending=[False, False, True, False]
    )
    route = ["vid", "stst", "rt"]
    of_route = own.drop_nulls("trip_id").unique(route, keep="first").select(*route, route_trip="trip_id")
    return own.join(of_route, on=route, how="left", maintain_order="left").select(
        "vid", "stst", "pid", "rt", "pings", pl.coalesce("trip_id", "route_trip").alias("trip_id")
    )


def add_schedule(labels: pl.DataFrame, trips: pl.DataFrame, stop_times: pl.DataFrame, day: date) -> pl.DataFrame:
    """`labels` with `scheduled_at` and `delay_s`, from the trip of the label's pid in `trips`, on stop and visit."""
    first = stop_times.group_by("trip_id").agg(pl.col("departure_time").min().alias("first_departure"))
    base = trips.join(first, on="trip_id", how="left").select("vid", "stst", "pid", "trip_id", base=day_base(day))
    times = stop_times.select("trip_id", pl.col("stop_id").alias("stpid"), "visit", "departure_time")
    return (
        labels.join(base, on=["vid", "stst", "pid"], how="left")
        .join(times, on=["trip_id", "stpid", "visit"], how="left")
        .with_columns((pl.col("base") + pl.duration(seconds="departure_time")).alias("scheduled_at"))
        .with_columns(((pl.col("departed_at") - pl.col("scheduled_at")).dt.total_microseconds() / 1e6).alias("delay_s"))
        .drop("trip_id", "base", "departure_time")
    )


def missing_trips(conn: psycopg.Connection, schedule: Schedule, day: date) -> pl.DataFrame:
    """The bus trips of service day `day` in the schedule's feed that no run was matched to, by any of its pids.

    The day's trips are those filed on `day` from `DAY_STARTS` on, and those filed on the next date before it.
    """
    feed_id = schedule.feed_id
    if feed_id is None:
        return pl.DataFrame(schema=MISSING_SCHEMA)
    buses = {row[0] for row in conn.execute(BUS_ROUTES, (feed_id, BUS_ROUTE_TYPE)).fetchall()}
    before = pl.read_database(
        "SELECT stst, trip_id FROM run_trip WHERE stsd = %(day)s AND feed_id = %(feed)s AND trip_id IS NOT NULL",
        conn,
        execute_options={"params": {"day": day - timedelta(days=1), "feed": feed_id}},
        schema_overrides={"stst": pl.Int64, "trip_id": pl.String},
    )
    with conn.transaction():
        conn.execute(LOOK_UP_TRIPS)
        starts = trip_starts(conn, feed_id=feed_id, service_date=day)
        next_starts = trip_starts(conn, feed_id=feed_id, service_date=day + timedelta(days=1))
    missing = unmatched(
        starts=starts,
        next_starts=next_starts,
        matched=set(schedule.run_trips.drop_nulls("trip_id").select("stst", "trip_id").iter_rows()),
        matched_before=set(before.iter_rows()),
        routes=buses,
    )
    details = {row[0]: row[1:] for row in conn.execute(TRIPS, (feed_id, [m[1] for m in missing])).fetchall()}
    rows: list[dict[str, object]] = []
    for rt, trip_id, next_date in missing:
        shape_id, block_id, starts, ends, stops = details[trip_id]
        filed = day + timedelta(days=next_date)
        rows.append(
            {
                "rt": rt,
                "trip_id": trip_id,
                "feed_id": feed_id,
                "service_date": filed,
                "pid": int(shape_id[-5:]) if shape_id else None,
                "block_id": block_id,
                "stst": starts + DAY_SECONDS * next_date,
                "starts_at": stop_time_utc(filed, starts),
                "ends_at": stop_time_utc(filed, ends),
                "stops": stops,
            }
        )
    return pl.DataFrame(rows, schema=MISSING_SCHEMA).sort("rt", "starts_at", "trip_id")


def add_evidence(missing: pl.DataFrame, pings: pl.DataFrame, tripless: pl.DataFrame) -> pl.DataFrame:
    """`missing` with two columns that say how sure it is that a trip didn't run.

    `maybe_run` is true when a run without a trip on the route starts where note 0009 would look for this one: at
    its start or up to `NEAR_SECONDS` before. `route_pings` counts the route's pings during the trip's scheduled
    time: 0 means nothing was heard from the route, so the trip may have run unseen.
    """
    starts = missing.select("rt", "trip_id", trip_stst="stst").join(tripless.select("rt", "stst").unique(), on="rt")
    near = starts.filter(
        pl.col("trip_stst") - pl.col("stst") >= 0, pl.col("trip_stst") - pl.col("stst") <= NEAR_SECONDS
    )
    times = {str(rt): of_route["tmstmp"].sort() for (rt,), of_route in pings.select("rt", "tmstmp").group_by("rt")}
    heard = [
        0
        if (at := times.get(rt)) is None
        else at.search_sorted(end, side="right") - at.search_sorted(start, side="left")
        for rt, start, end in missing.select("rt", "starts_at", "ends_at").iter_rows()
    ]
    return missing.with_columns(
        pl.col("trip_id").is_in(near["trip_id"].unique().implode()).alias("maybe_run"),
        pl.Series("route_pings", heard, dtype=pl.Int32),
    )


def unmatched(
    *,
    starts: Starts,
    next_starts: Starts,
    matched: set[tuple[int, str]],
    matched_before: set[tuple[int, str]],
    routes: set[str],
) -> list[tuple[str, str, bool]]:
    """The trips of a service day no run has, as (route, trip, filed under the next date).

    `starts` and `next_starts` are the feed's trips on the day and the next date. `matched` holds the day's runs as
    (`stst`, trip), and `matched_before` the day before's. The same trip ID runs on many dates, so a match counts
    only for the date it is on: the next one when the trip starts before the run's `stst`.
    """
    first = {trip: start for (_, start), trips in starts.items() for trip, _ in trips}
    next_first = {trip: start for (_, start), trips in next_starts.items() for trip, _ in trips}
    taken = {trip for stst, trip in matched if first.get(trip, -1) >= stst}
    taken |= {trip for stst, trip in matched_before if first.get(trip, stst) < stst}
    next_taken = {trip for stst, trip in matched if next_first.get(trip, stst) < stst}
    own = [
        (rt, trip, False)
        for (rt, start), trips in starts.items()
        for trip, _ in trips
        if rt in routes and start >= DAY_STARTS and trip not in taken
    ]
    after_midnight = [
        (rt, trip, True)
        for (rt, start), trips in next_starts.items()
        for trip, _ in trips
        if rt in routes and start < DAY_STARTS and trip not in next_taken
    ]
    return own + after_midnight
