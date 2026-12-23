"""Reading the schedule in force: which loaded feed applies, its stop times as UTC, and what the poller asks.

The rules are in docs/design/0003-gtfs-schedule.md. `feed_in_force` picks, for an observation at a
time on a service date, the newest feed fetched at or before that time whose service dates cover the
date, so a feature rebuilt later sees the schedule the service had live. `stop_time_utc` turns a
stop time (seconds from the start of a service day) into naive UTC.

The poller (#4, docs/design/0004-vehicle-positions.md) asks two things. `bus_routes` lists the bus
routes in force on a date with that day's scheduled trips, for grouping busy routes together.
`next_departure` gives when an empty group next runs: the earliest trip start of its routes at or
after a time, looking `HORIZON_DAYS` service days ahead. A service runs on a date when its calendar
range and weekday include the date, or calendar_dates adds it, and calendar_dates doesn't remove it.

A vehicle's trip is found from the keys Bus Tracker sends: route, service date (`stsd`), scheduled start
(`stst`, the departure at the trip's first stop) and pattern (`pid`). `trip_starts` reads a feed's trips on a
date by route and start. Route, date and start name one trip on most observations. When they name more,
`pick_trip` breaks the tie on `pid`, which is the last five digits of the trip's `shape_id` (the first digits are
the schedule period, the pick, so no pick is hard-coded). Only a single trip is a match: no trip, or a tie `pid`
can't break, is None. `pick_trips` does this for a day's runs. It looks for a run that starts after midnight
under the next date, where CTA's feed files it, and gives a run whose pattern starts before its trip's first stop
the one free trip on its `pid` that starts up to `NEAR_SECONDS` later (note 0009). `labels.run_trip` stores each
run's trip in each feed, with when the feed was fetched (note 0008).
"""

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import LiteralString

import psycopg
from psycopg import sql

from chicago_streets.ingest.utils import CHICAGO

# GTFS counts a service day's times from noon minus 12 hours, local time, which is right on the days
# clocks change: noon is never skipped or repeated.
NOON = time(12)
TWELVE_HOURS = timedelta(hours=12)
# GTFS's route_type for a bus.
BUS_ROUTE_TYPE = 3
# How many service days next_departure looks ahead, today included: a weekday-only route on a Friday
# evening is found on Monday.
HORIZON_DAYS = 7
# The seconds in a service day. A run's `stst` at or past this is a trip that starts after midnight.
DAY_SECONDS = 86_400
# How long after a run's `stst` its trip's first departure can be, when the run's pattern starts before the trip's
# first stop. Note 0009 measured it: 60 loses a fifth of the right trips, and 180 adds more wrong ones than right.
NEAR_SECONDS = 120

# {(route, first stop's departure): [(trip ID, shape ID)]}: a feed's trips on one date, as `trip_starts` reads them.
type Starts = dict[tuple[str, int], list[tuple[str, str | None]]]
# A run on one service day, as Bus Tracker names it: (`rt`, `stst`, `pid`).
type Run = tuple[str, int, int]
# gtfs_calendar's weekday columns, in date.weekday() order.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# The services that run on %(service_date)s in %(feed_id)s; {weekday} is the date's calendar column. The two
# queries below take it as {active_services}.
ACTIVE_SERVICES = """
    SELECT service_id FROM gtfs_calendar
    WHERE feed_id = %(feed_id)s AND %(service_date)s BETWEEN start_date AND end_date AND {weekday} = 1
    UNION
    SELECT service_id FROM gtfs_calendar_dates
    WHERE feed_id = %(feed_id)s AND date = %(service_date)s AND exception_type = 1
    EXCEPT
    SELECT service_id FROM gtfs_calendar_dates
    WHERE feed_id = %(feed_id)s AND date = %(service_date)s AND exception_type = 2
"""

# Each bus route and its trips on the date; a route with none that day counts 0.
SELECT_BUS_ROUTES = """
    SELECT r.route_id, count(t.trip_id)
    FROM gtfs_routes r
    LEFT JOIN gtfs_trips t
      ON t.feed_id = r.feed_id AND t.route_id = r.route_id AND t.service_id IN ({active_services})
    WHERE r.feed_id = %(feed_id)s AND r.route_type = %(route_type)s
    GROUP BY r.route_id
    ORDER BY count(t.trip_id) DESC, r.route_id
"""

# The earliest trip start (departure at its first stop) of the routes on the date, at or after %(from_seconds)s.
SELECT_FIRST_DEPARTURE = """
    SELECT min(st.departure_time)
    FROM gtfs_trips t
    JOIN gtfs_stop_times st ON st.feed_id = t.feed_id AND st.trip_id = t.trip_id
    WHERE t.feed_id = %(feed_id)s
      AND t.route_id = ANY(%(route_ids)s)
      AND t.service_id IN ({active_services})
      AND st.stop_sequence = (
          SELECT min(stop_sequence) FROM gtfs_stop_times WHERE feed_id = t.feed_id AND trip_id = t.trip_id
      )
      AND st.departure_time >= %(from_seconds)s
"""

# Every trip of the feed on the date: its route, its first stop's departure and its shape.
SELECT_TRIP_STARTS = """
    SELECT t.route_id, st.departure_time, t.trip_id, t.shape_id
    FROM gtfs_trips t
    JOIN gtfs_stop_times st ON st.feed_id = t.feed_id AND st.trip_id = t.trip_id
    WHERE t.feed_id = %(feed_id)s
      AND t.service_id IN ({active_services})
      AND st.stop_sequence = (
          SELECT min(stop_sequence) FROM gtfs_stop_times WHERE feed_id = t.feed_id AND trip_id = t.trip_id
      )
"""

SELECT_FEED_IN_FORCE = """
    SELECT feed_id FROM gtfs_feed
    WHERE fetched_at <= %(observed_at)s
      AND %(service_date)s BETWEEN first_service_date AND last_service_date
    ORDER BY fetched_at DESC, feed_id
    LIMIT 1
"""


def feed_in_force(conn: psycopg.Connection, *, observed_at: datetime, service_date: date) -> str | None:
    """The ID of the schedule in force for `service_date`, as known at `observed_at` (naive UTC).

    That is the newest feed fetched at or before `observed_at` whose service dates cover
    `service_date`. None when no loaded feed does. Two feeds fetched at the same moment tie-break on
    `feed_id`, so the answer doesn't change between calls.
    """
    row = conn.execute(SELECT_FEED_IN_FORCE, {"observed_at": observed_at, "service_date": service_date}).fetchone()
    return None if row is None else row[0]


def stop_time_utc(service_date: date, seconds: int) -> datetime:
    """A stop time on `service_date`, given as seconds from the start of the service day, as naive UTC.

    The day starts at noon minus 12 hours, Chicago time: 01:00 on the day clocks go back, 23:00 the
    evening before on the day they go forward. Times past 24:00 fall on the next calendar day.
    """
    noon = datetime.combine(service_date, NOON, tzinfo=CHICAGO).astimezone(UTC)
    return (noon - TWELVE_HOURS + timedelta(seconds=seconds)).replace(tzinfo=None)


@dataclass(frozen=True, kw_only=True)
class RouteTrips:
    """A bus route and how many trips it is scheduled to run on a service date."""

    route_id: str
    trips: int


def on_date(query: LiteralString, service_date: date) -> sql.Composed:
    """`query` with `{active_services}` filled in for `service_date`: its weekday picks the calendar column."""
    weekday = sql.Identifier(WEEKDAYS[service_date.weekday()])
    return sql.SQL(query).format(active_services=sql.SQL(ACTIVE_SERVICES).format(weekday=weekday))


def bus_routes(conn: psycopg.Connection, *, service_date: date, observed_at: datetime) -> list[RouteTrips]:
    """The bus routes of the feed in force for `service_date` as known at `observed_at`, busiest first.

    Ranked by the day's scheduled trips, ties by route ID. Empty when no loaded feed covers the date.
    """
    feed = feed_in_force(conn, observed_at=observed_at, service_date=service_date)
    if feed is None:
        return []
    params = {"feed_id": feed, "service_date": service_date, "route_type": BUS_ROUTE_TYPE}
    rows = conn.execute(on_date(SELECT_BUS_ROUTES, service_date), params).fetchall()
    return [RouteTrips(route_id=route_id, trips=trips) for route_id, trips in rows]


def next_departure(conn: psycopg.Connection, *, route_ids: list[str], after: datetime) -> datetime | None:
    """The earliest trip start of any of `route_ids` at or after `after`, as naive UTC.

    `after` is naive UTC, and is also when the schedule is known: each service date uses its feed in
    force at `after`. It looks at yesterday's service date (for trips past 24:00) and `HORIZON_DAYS`
    from today's. None when none of the routes has a trip in that span.
    """
    today = after.replace(tzinfo=UTC).astimezone(CHICAGO).date()
    found: list[datetime] = []
    for offset in range(-1, HORIZON_DAYS):
        service_date = today + timedelta(days=offset)
        feed = feed_in_force(conn, observed_at=after, service_date=service_date)
        if feed is None:
            continue
        from_seconds = math.ceil((after - stop_time_utc(service_date, 0)).total_seconds())
        params = {"feed_id": feed, "service_date": service_date, "route_ids": route_ids, "from_seconds": from_seconds}
        row = conn.execute(on_date(SELECT_FIRST_DEPARTURE, service_date), params).fetchone()
        if row is not None and row[0] is not None:
            found.append(stop_time_utc(service_date, row[0]))
    return min(found, default=None)


def pick_trip(candidates: list[tuple[str, str | None]], *, pid: int) -> str | None:
    """The one trip among `candidates` (trip ID, shape ID): the only one, or the only one whose shape ends in `pid`.

    `pid` is padded to five digits, so a six-digit pid never breaks a tie. None when no single trip is left.
    """
    if len(candidates) == 1:
        return candidates[0][0]
    on_pattern = on_pid(candidates, pid=pid)
    return on_pattern[0] if len(on_pattern) == 1 else None


def on_pid(candidates: Iterable[tuple[str, str | None]], *, pid: int) -> list[str]:
    """The trip IDs among `candidates` (trip ID, shape ID) whose shape ends in `pid`, padded to five digits."""
    pattern = f"{pid:05d}"
    return [trip_id for trip_id, shape_id in candidates if shape_id is not None and shape_id[-5:] == pattern]


def pick_trips(runs: Iterable[Run], *, starts: Starts, next_starts: Starts) -> dict[Run, str | None]:
    """Each run's trip in one feed, or None: `starts` is the feed's trips on the runs' day, `next_starts` the day after.

    The three rules of note 0009, in order:

    1. A run's candidates are the trips of its route that start at its `stst` on its day.
    2. When there are none, they are the trips that start at `stst` less a day on the next date: Bus Tracker keeps
       a trip that starts after midnight on the day before, and CTA's feed files it under the next date.
       `pick_trip` takes one of the candidates.
    3. A run with no candidates gets the trip on its `pid` that starts up to `NEAR_SECONDS` after its `stst`, when
       that is the one such trip, no run names it by its start (rules 1 and 2), and no other run would get it.
    """
    runs = list(runs)

    def starting(rt: str, start: int) -> list[tuple[str, str | None]]:
        return starts.get((rt, start)) or next_starts.get((rt, start - DAY_SECONDS), [])

    named = {trip_id for rt, stst, _ in runs for trip_id, _ in starting(rt, stst)}
    near: dict[Run, str] = {}
    for rt, stst, pid in runs:
        if not starting(rt, stst):
            later = (trip for offset in range(1, NEAR_SECONDS + 1) for trip in starting(rt, stst + offset))
            free = [trip_id for trip_id in on_pid(later, pid=pid) if trip_id not in named]
            if len(free) == 1:
                near[rt, stst, pid] = free[0]
    wanted = Counter(near.values())
    trips = {(rt, stst, pid): pick_trip(starting(rt, stst), pid=pid) for rt, stst, pid in runs}
    return trips | {run: trip_id for run, trip_id in near.items() if wanted[trip_id] == 1}


def trip_starts(conn: psycopg.Connection, *, feed_id: str, service_date: date) -> Starts:
    """{(route, first stop's departure): [(trip ID, shape ID)]} for every trip of `feed_id` on `service_date`.

    The departure is seconds from the start of the service day, as Bus Tracker's `stst`. An entry is `pick_trip`'s
    candidates for a run on that route with that start.
    """
    params = {"feed_id": feed_id, "service_date": service_date}
    starts: Starts = {}
    for route_id, start, trip_id, shape_id in conn.execute(on_date(SELECT_TRIP_STARTS, service_date), params):
        starts.setdefault((route_id, start), []).append((trip_id, shape_id))
    return starts
