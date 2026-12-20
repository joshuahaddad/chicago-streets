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

`match_trip` finds the trip a vehicle is running, as of when it was observed, from the keys Bus
Tracker sends: route, service date (`stsd`), scheduled start (`stst`, the departure at the trip's
first stop) and pattern (`pid`). Route, date and start name one trip on most observations. When they
name more, `pick_trip` breaks the tie on `pid`, which is the last five digits of the trip's
`shape_id` (the first digits are the schedule period, the pick, so no pick is hard-coded). Only a
single trip is a match: no trip, or a tie `pid` can't break, is None. The match is computed when it
is asked for, never stored, so a feed loaded later can't leave it wrong.
"""

import math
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

# The trips of a route on the date whose first stop's departure is %(scheduled_start)s, with their shapes.
SELECT_TRIP_CANDIDATES = """
    SELECT t.trip_id, t.shape_id
    FROM gtfs_trips t
    JOIN gtfs_stop_times st ON st.feed_id = t.feed_id AND st.trip_id = t.trip_id
    WHERE t.feed_id = %(feed_id)s
      AND t.route_id = %(route_id)s
      AND t.service_id IN ({active_services})
      AND st.stop_sequence = (
          SELECT min(stop_sequence) FROM gtfs_stop_times WHERE feed_id = t.feed_id AND trip_id = t.trip_id
      )
      AND st.departure_time = %(scheduled_start)s
"""

# Every trip of the feed on the date, by route and first stop's departure, with its shape: `trip_starts` reads a
# whole day at once, for `features.day`, and picks a trip as `match_trip` does.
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

SELECT_STOP_DEPARTURES = """
    SELECT trip_id, stop_id, departure_time FROM gtfs_stop_times
    WHERE feed_id = %(feed_id)s AND trip_id = ANY(%(trip_ids)s)
    ORDER BY trip_id, stop_sequence
"""

SELECT_FEEDS_COVERING = """
    SELECT feed_id, fetched_at FROM gtfs_feed
    WHERE %(service_date)s BETWEEN first_service_date AND last_service_date
    ORDER BY fetched_at, feed_id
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


@dataclass(frozen=True, kw_only=True)
class TripMatch:
    """The trip a vehicle is running: its ID within the feed it comes from."""

    feed_id: str
    trip_id: str


def pick_trip(candidates: list[tuple[str, str | None]], *, pid: int) -> str | None:
    """The one trip among `candidates` (trip ID, shape ID): the only one, or the only one whose shape ends in `pid`.

    `pid` is padded to five digits, so a six-digit pid never breaks a tie. None when no single trip is left.
    """
    if len(candidates) == 1:
        return candidates[0][0]
    pattern = f"{pid:05d}"
    on_pattern = [trip_id for trip_id, shape_id in candidates if shape_id is not None and shape_id[-5:] == pattern]
    return on_pattern[0] if len(on_pattern) == 1 else None


def match_trip(
    conn: psycopg.Connection,
    *,
    route_id: str,
    service_date: date,
    scheduled_start: int,
    pid: int,
    observed_at: datetime,
) -> TripMatch | None:
    """The trip on `route_id` starting at `scheduled_start` on `service_date`, in the feed in force at `observed_at`.

    `scheduled_start` is seconds from the start of the service day, as Bus Tracker's `stst`;
    `observed_at` is naive UTC. None when no feed covers the date, or no single trip matches.
    """
    feed = feed_in_force(conn, observed_at=observed_at, service_date=service_date)
    if feed is None:
        return None
    params = {"feed_id": feed, "service_date": service_date, "route_id": route_id, "scheduled_start": scheduled_start}
    candidates = conn.execute(on_date(SELECT_TRIP_CANDIDATES, service_date), params).fetchall()
    trip_id = pick_trip(candidates, pid=pid)
    return None if trip_id is None else TripMatch(feed_id=feed, trip_id=trip_id)


@dataclass(frozen=True, kw_only=True)
class Feed:
    """A loaded feed and when it was fetched: from then on, it is known."""

    feed_id: str
    fetched_at: datetime


def feeds_covering(conn: psycopg.Connection, service_date: date) -> list[Feed]:
    """Every loaded feed whose service dates cover `service_date`, oldest fetch first, ties by `feed_id`."""
    rows = conn.execute(SELECT_FEEDS_COVERING, {"service_date": service_date}).fetchall()
    return [Feed(feed_id=feed_id, fetched_at=fetched_at) for feed_id, fetched_at in rows]


def in_force(feeds: list[Feed], observed_at: datetime) -> Feed | None:
    """`feed_in_force` on `feeds_covering`'s list: the newest fetched by `observed_at`, ties by `feed_id`."""
    known = [f for f in feeds if f.fetched_at <= observed_at]
    if not known:
        return None
    newest = max(f.fetched_at for f in known)
    return min((f for f in known if f.fetched_at == newest), key=lambda f: f.feed_id)


def trip_starts(
    conn: psycopg.Connection, *, feed_id: str, service_date: date
) -> dict[tuple[str, int], list[tuple[str, str | None]]]:
    """{(route, first stop's departure): [(trip ID, shape ID)]} for every trip of `feed_id` on `service_date`.

    `pick_trip` on one entry gives what `match_trip` gives for that route and start in this feed.
    """
    params = {"feed_id": feed_id, "service_date": service_date}
    starts: dict[tuple[str, int], list[tuple[str, str | None]]] = {}
    for route_id, start, trip_id, shape_id in conn.execute(on_date(SELECT_TRIP_STARTS, service_date), params):
        starts.setdefault((route_id, start), []).append((trip_id, shape_id))
    return starts


def stop_departures(
    conn: psycopg.Connection, *, feed_id: str, trip_ids: list[str]
) -> dict[str, list[tuple[str, int | None]]]:
    """{trip ID: [(stop ID, departure seconds)] in stop order} for the trips of `feed_id` asked for."""
    departures: dict[str, list[tuple[str, int | None]]] = {}
    for trip_id, stop_id, departure in conn.execute(SELECT_STOP_DEPARTURES, {"feed_id": feed_id, "trip_ids": trip_ids}):
        departures.setdefault(trip_id, []).append((stop_id, departure))
    return departures
