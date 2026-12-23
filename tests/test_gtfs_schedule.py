"""Reading the schedule in force: which feed covers a date as known at a time, and stop times as UTC (note 0003)."""

from datetime import UTC, date, datetime

import psycopg
import pytest
from conftest import GTFS_FILES, gtfs_zip

from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.ingest.gtfs.schedule import (
    NEAR_SECONDS,
    RouteTrips,
    bus_routes,
    feed_in_force,
    next_departure,
    pick_trip,
    pick_trips,
    stop_time_utc,
    trip_starts,
)
from chicago_streets.ingest.utils import CHICAGO

CALENDAR_HEADER = GTFS_FILES["calendar.txt"].splitlines()[0]
FETCHED_AT = datetime(2026, 11, 11, 9)

# The shared feed, plus X9: a weekday rush-hour route on its own service (no 26 Nov removal, no 2 Jan addition),
# and a rail route the poller must not get. Route 22 runs at 08:15 and 25:20 on service 68201.
ROUTES = GTFS_FILES["routes.txt"] + "50066,X9,X9,Ashland Express,3,,,\n50066,Red,,Red Line,1,,,\n"
CALENDAR = GTFS_FILES["calendar.txt"] + "68202,1,1,1,1,1,0,0,20261029,20261231\n"
TRIPS = GTFS_FILES["trips.txt"] + (
    "X9,68202,6820000091,0,,,North,1,91\nX9,68202,6820000092,1,,,South,1,92\nRed,68201,6820000099,0,,,North,1,99\n"
)
STOP_TIMES = GTFS_FILES["stop_times.txt"] + (
    "6820000091,07:00:00,07:00:00,1001,1,,0,0\n6820000091,07:30:00,07:30:00,1002,2,,0,9000\n"
    "6820000092,17:00:00,17:00:00,1002,1,,0,0\n6820000092,17:30:00,17:30:00,1001,2,,0,9000\n"
    "6820000099,06:00:00,06:00:00,1001,1,,0,0\n"
)


def utc(*local):
    """A Chicago wall-clock time as naive UTC, so cases read in local time."""
    return datetime(*local, tzinfo=CHICAGO).astimezone(UTC).replace(tzinfo=None)


@pytest.fixture
def feed(conn, tmp_path):
    path = gtfs_zip(
        tmp_path / "a.zip", routes_txt=ROUTES, calendar_txt=CALENDAR, trips_txt=TRIPS, stop_times_txt=STOP_TIMES
    )
    return load_feed(conn, path, published_at=None, fetched_at=FETCHED_AT).feed_id


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


@pytest.fixture
def two_feeds(conn, tmp_path):
    """Feed A, fetched 11 Nov, covers 29 Oct to 2 Jan. Feed B, fetched 20 Nov, covers 15 Nov to 28 Feb."""
    a = load_feed(conn, gtfs_zip(tmp_path / "a.zip"), published_at=None, fetched_at=datetime(2026, 11, 11, 9))
    b = load_feed(
        conn,
        gtfs_zip(
            tmp_path / "b.zip",
            calendar_txt=f"{CALENDAR_HEADER}\n68301,1,1,1,1,1,0,0,20261115,20270228\n",
            calendar_dates_txt="service_id,date,exception_type\n",
        ),
        published_at=None,
        fetched_at=datetime(2026, 11, 20, 9),
    )
    return a.feed_id, b.feed_id


@pytest.mark.parametrize(
    ("observed_at", "service_date", "expected"),
    [
        pytest.param(datetime(2026, 11, 10, 12), date(2026, 11, 10), None, id="before-any-feed-was-fetched"),
        pytest.param(datetime(2026, 11, 15, 12), date(2026, 11, 15), "a", id="only-a-was-fetched"),
        pytest.param(datetime(2026, 11, 20, 8, 59), date(2026, 11, 20), "a", id="a-minute-before-b-was-fetched"),
        pytest.param(datetime(2026, 11, 20, 9), date(2026, 11, 20), "b", id="the-moment-b-was-fetched"),
        pytest.param(datetime(2026, 11, 21, 12), date(2026, 11, 1), "a", id="b-is-newer-but-does-not-cover-the-date"),
        pytest.param(datetime(2027, 1, 10, 12), date(2027, 1, 10), "b", id="only-b-covers-the-date"),
        pytest.param(datetime(2027, 3, 5, 12), date(2027, 3, 5), None, id="no-feed-covers-the-date"),
    ],
)
def test_the_feed_in_force_is_the_newest_fetched_by_then_that_covers_the_date(
    conn, two_feeds, observed_at, service_date, expected
):
    feeds = dict(zip("ab", two_feeds, strict=True))
    assert feed_in_force(conn, observed_at=observed_at, service_date=service_date) == feeds.get(expected)


@pytest.mark.parametrize(
    ("service_date", "seconds", "utc"),
    [
        pytest.param(date(2026, 11, 20), 29700, datetime(2026, 11, 20, 14, 15), id="08:15-cst"),
        pytest.param(date(2026, 7, 20), 29700, datetime(2026, 7, 20, 13, 15), id="08:15-cdt"),
        pytest.param(date(2026, 11, 20), 91800, datetime(2026, 11, 21, 7, 30), id="25:30-is-01:30-the-next-day"),
        # Clocks went back at 02:00 CDT on 1 Nov 2026: the service day starts at 01:00 CDT (noon minus 12 hours).
        pytest.param(date(2026, 11, 1), 0, datetime(2026, 11, 1, 6), id="fall-back-day-starts-at-01:00-cdt"),
        pytest.param(date(2026, 11, 1), 28800, datetime(2026, 11, 1, 14), id="fall-back-08:00-cst"),
        # Clocks go forward at 02:00 CST on 14 Mar 2027: the service day starts at 23:00 CST the evening before.
        pytest.param(date(2027, 3, 14), 0, datetime(2027, 3, 14, 5), id="spring-forward-day-starts-at-23:00-cst"),
        pytest.param(date(2027, 3, 14), 28800, datetime(2027, 3, 14, 13), id="spring-forward-08:00-cdt"),
    ],
)
def test_a_stop_time_is_naive_utc_counted_from_noon_minus_twelve_hours(service_date, seconds, utc):
    assert stop_time_utc(service_date, seconds) == utc


@pytest.mark.parametrize(
    ("routes", "after", "expected"),
    [
        pytest.param(["22"], utc(2026, 11, 20, 10), utc(2026, 11, 21, 1, 20), id="tonight-past-24:00"),
        pytest.param(["22"], utc(2026, 11, 21, 0, 30), utc(2026, 11, 21, 1, 20), id="yesterdays-trip-past-midnight"),
        pytest.param(["22"], utc(2026, 11, 21, 1, 21), utc(2026, 11, 23, 8, 15), id="weekend-waits-for-monday"),
        pytest.param(["22"], utc(2026, 11, 26, 1, 21), utc(2026, 11, 27, 8, 15), id="a-removed-date-is-skipped"),
        pytest.param(["22"], utc(2026, 11, 20, 8, 15), utc(2026, 11, 20, 8, 15), id="a-departure-at-after-counts"),
        pytest.param(["X9"], utc(2026, 11, 25, 12), utc(2026, 11, 25, 17), id="rush-route-waits-for-the-pm-rush"),
        pytest.param(["22", "X9"], utc(2026, 11, 20, 6), utc(2026, 11, 20, 7), id="earliest-of-the-group"),
        pytest.param(["22"], utc(2027, 1, 3, 2), None, id="nothing-after-the-feed-ends"),
    ],
)
def test_the_next_departure_is_the_earliest_trip_start_at_or_after_a_time(conn, feed, routes, after, expected):
    assert next_departure(conn, route_ids=routes, after=after) == expected


def test_no_next_departure_without_a_feed(conn):
    assert next_departure(conn, route_ids=["22"], after=utc(2026, 11, 20, 10)) is None


def test_the_next_departure_looks_seven_service_days_ahead(conn, tmp_path):
    # Service 68201 only on Saturday 2 January: from Christmas Day it is eight days out.
    calendar = f"{CALENDAR_HEADER}\n68201,0,0,0,0,0,0,0,20261225,20261231\n"
    load_feed(conn, gtfs_zip(tmp_path / "a.zip", calendar_txt=calendar), published_at=None, fetched_at=FETCHED_AT)
    assert next_departure(conn, route_ids=["22"], after=utc(2026, 12, 25, 9)) is None
    assert next_departure(conn, route_ids=["22"], after=utc(2026, 12, 27, 9)) == utc(2027, 1, 2, 8, 15)


def test_each_service_date_uses_its_own_feed_in_force(conn, feed, tmp_path):
    # Feed B, fetched 20 Nov, covers 23 Nov onwards and moves route 22's first trip to 09:00.
    later = gtfs_zip(
        tmp_path / "b.zip",
        calendar_txt=f"{CALENDAR_HEADER}\n68201,1,1,1,1,1,0,0,20261123,20270228\n",
        calendar_dates_txt="service_id,date,exception_type\n",
        stop_times_txt=GTFS_FILES["stop_times.txt"].replace("08:15:00", "09:00:00"),
    )
    load_feed(conn, later, published_at=None, fetched_at=datetime(2026, 11, 20, 9))
    assert next_departure(conn, route_ids=["22"], after=utc(2026, 11, 21, 12)) == utc(2026, 11, 23, 9)


@pytest.mark.parametrize(
    ("service_date", "expected"),
    [
        pytest.param(date(2026, 11, 20), [("22", 2), ("X9", 2)], id="a-weekday-ties-break-on-route"),
        pytest.param(date(2026, 11, 26), [("X9", 2), ("22", 0)], id="22-removed-on-26-nov"),
        pytest.param(date(2027, 1, 2), [("22", 2), ("X9", 0)], id="22-added-on-2-jan"),
    ],
)
def test_bus_routes_are_ranked_by_the_days_trips(conn, feed, service_date, expected):
    routes = bus_routes(conn, service_date=service_date, observed_at=utc(2026, 11, 20, 12))
    assert routes == [RouteTrips(route_id=route, trips=trips) for route, trips in expected]


def test_no_bus_routes_without_a_feed(conn):
    assert bus_routes(conn, service_date=date(2026, 11, 20), observed_at=utc(2026, 11, 20, 12)) == []


# Route 22 gets a third trip that starts at 08:15 like 6820000001, on another pattern (pid 5433): a tie only pid breaks.
TIED_TRIPS = GTFS_FILES["trips.txt"] + "22,68201,6820000003,1,682000000702,68205433,South,1,3\n"
TIED_STOP_TIMES = GTFS_FILES["stop_times.txt"] + "6820000003,08:15:00,08:15:00,1002,1,Harrison,0,0\n"
FRIDAY = date(2026, 11, 20)


def load_tied(conn, path, **replace):
    files = {"trips_txt": TIED_TRIPS, "stop_times_txt": TIED_STOP_TIMES, **replace}
    return load_feed(conn, gtfs_zip(path, **files), published_at=None, fetched_at=FETCHED_AT).feed_id


def test_trip_starts_holds_every_trip_of_the_date_by_route_and_first_departure(conn, tmp_path):
    feed = load_tied(conn, tmp_path / "a.zip")
    assert {key: sorted(trips) for key, trips in trip_starts(conn, feed_id=feed, service_date=FRIDAY).items()} == {
        ("22", 29700): [("6820000001", "68205432"), ("6820000003", "68205433")],
        ("22", 91200): [("6820000002", "68205432")],
    }


def test_trip_starts_has_no_trip_on_a_date_its_service_does_not_run(conn, tmp_path):
    feed = load_tied(conn, tmp_path / "a.zip")
    thursday = date(2026, 11, 26)  # calendar_dates removes service 68201.
    assert trip_starts(conn, feed_id=feed, service_date=thursday) == {}


@pytest.mark.parametrize(
    ("candidates", "pid", "expected"),
    [
        pytest.param([], 5432, None, id="none"),
        pytest.param([("t1", "68205432")], 1, "t1", id="one-whatever-its-shape"),
        pytest.param([("t1", "68205432"), ("t2", "68205433")], 5433, "t2", id="pid-picks-one"),
        pytest.param([("t1", "68205432"), ("t2", "68305432")], 5432, None, id="pid-matches-both"),
        pytest.param([("t1", "68205432"), ("t2", None)], 5432, "t1", id="a-trip-with-no-shape-never-matches"),
        pytest.param([("t1", "68205432"), ("t2", "68205433")], 123456, None, id="a-six-digit-pid-breaks-no-tie"),
        pytest.param([("t1", "68305432"), ("t2", "68305433")], 5433, "t2", id="whatever-the-pick-in-the-shape"),
    ],
)
def test_pick_trip(candidates, pid, expected):
    assert pick_trip(candidates, pid=pid) == expected


def test_pick_trips_finds_a_run_that_starts_after_midnight_under_the_next_date_unless_its_own_day_has_the_start():
    starts = {("22", 29700): [("t1", "68205432")], ("22", 91200): [("own", "68205432")]}
    next_starts = {("22", 2400): [("next", "68205432")], ("22", 4800): [("loses", "68205432")]}
    next_tied = {("9", 600): [("a", "68205432"), ("b", "68205433")]}
    runs = [("22", 29700, 5432), ("22", 88800, 5432), ("22", 91200, 5432), ("22", 2400, 5432), ("9", 87000, 5433)]

    assert pick_trips(runs, starts=starts, next_starts=next_starts | next_tied) == {
        ("22", 29700, 5432): "t1",
        ("22", 88800, 5432): "next",  # 24:40 is 00:40 on the next date.
        ("22", 91200, 5432): "own",  # Its own day files a 25:20 trip, so the next date's 01:20 is not looked at.
        ("22", 2400, 5432): None,  # 00:40 on its own day is not the next date's 00:40.
        ("9", 87000, 5433): "b",  # The pid breaks a tie there too.
    }


P5432, P5433 = "68205432", "68205433"


@pytest.mark.parametrize(
    ("starts", "runs", "expected"),
    [
        pytest.param({("22", 30060): [("t", P5432)]}, [("22", 30000, 5432)], ["t"], id="a-minute-later-on-its-pid"),
        pytest.param(
            {("22", 30000 + NEAR_SECONDS): [("t", P5432)]}, [("22", 30000, 5432)], ["t"], id="the-windows-last-second"
        ),
        pytest.param(
            {("22", 30001 + NEAR_SECONDS): [("t", P5432)]}, [("22", 30000, 5432)], [None], id="a-second-past-the-window"
        ),
        pytest.param({("22", 29940): [("t", P5432)]}, [("22", 30000, 5432)], [None], id="a-trip-before-the-start"),
        pytest.param({("22", 30060): [("t", P5433)]}, [("22", 30000, 5432)], [None], id="another-pid"),
        pytest.param({("22", 30060): [("t", None)]}, [("22", 30000, 5432)], [None], id="a-trip-with-no-shape"),
        pytest.param({("9", 30060): [("t", P5432)]}, [("22", 30000, 5432)], [None], id="another-route"),
        pytest.param(
            {("22", 30030): [("a", P5432)], ("22", 30090): [("b", P5432)]},
            [("22", 30000, 5432)],
            [None],
            id="two-trips-in-the-window",
        ),
        pytest.param(
            {("22", 30030): [("a", P5432)], ("22", 30090): [("b", P5433)]},
            [("22", 30000, 5432)],
            ["a"],
            id="two-trips-and-one-on-its-pid",
        ),
        pytest.param(
            {("22", 30060): [("t", P5432)]},
            [("22", 30000, 5432), ("22", 30060, 5432)],
            [None, "t"],
            id="a-trip-another-run-names-by-its-start",
        ),
        pytest.param(
            {("22", 30060): [("a", P5432), ("b", P5432)]},
            [("22", 30000, 5432), ("22", 30060, 5432)],
            [None, None],
            id="a-trip-in-a-tie-another-run-names",
        ),
        pytest.param(
            {("22", 30060): [("t", P5432)]},
            [("22", 30000, 5432), ("22", 30030, 5432)],
            [None, None],
            id="two-runs-that-would-share-a-trip",
        ),
        pytest.param(
            {("22", 30000): [("a", P5433), ("b", P5433)], ("22", 30060): [("t", P5432)]},
            [("22", 30000, 5432)],
            [None],
            id="a-tie-at-its-start-is-not-tried",
        ),
    ],
)
def test_pick_trips_gives_a_run_with_no_trip_at_its_start_the_one_free_trip_on_its_pid_that_starts_just_after(
    starts, runs, expected
):
    assert pick_trips(runs, starts=starts, next_starts={}) == dict(zip(runs, expected, strict=True))


def test_pick_trips_finds_a_near_trip_under_the_next_date_too():
    next_starts = {("22", 2460): [("t", P5432)]}

    assert pick_trips([("22", 88800, 5432)], starts={}, next_starts=next_starts) == {("22", 88800, 5432): "t"}
