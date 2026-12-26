"""Scheduled times after midnight and at a stop visited twice, and which trips count as missing."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import polars as pl

from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets_explorer.schedule import (
    MISSING_SCHEMA,
    add_evidence,
    add_schedule,
    pick_run_trips,
    unmatched,
    with_visits,
)

DAY = date(2026, 12, 17)
CHICAGO = ZoneInfo("America/Chicago")
HOUR = 3600


def chicago(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=CHICAGO).astimezone(UTC).replace(tzinfo=None)


def stop_times(*rows):
    names = ("trip_id", "stop_id", "stop_sequence", "departure_time")
    return with_visits(pl.DataFrame(rows, schema=names, orient="row"))


def labels(*rows, day=DAY, times):
    """(delay_s, scheduled_at) of each (stst, trip, stop, visit, departed_at)."""
    schema = {
        "vid": pl.String,
        "stst": pl.Int32,
        "stpid": pl.String,
        "visit": pl.Int16,
        "departed_at": pl.Datetime("us"),
    }
    frame = pl.DataFrame(
        [("7", stst, stop, visit, at) for stst, _, stop, visit, at in rows], schema=schema, orient="row"
    )
    trips = pl.DataFrame(
        list({("7", stst, 1, trip) for stst, trip, *_ in rows}),
        schema={"vid": pl.String, "stst": pl.Int32, "pid": pl.Int32, "trip_id": pl.String},
        orient="row",
    )
    return (
        add_schedule(frame.with_columns(pl.lit(1, dtype=pl.Int32).alias("pid")), trips, times, day)
        .select("delay_s", "scheduled_at")
        .rows()
    )


def test_a_run_after_midnight_takes_its_times_from_the_next_dates_trip():
    # Bus Tracker's 24:30 on the 17th is the feed's 00:30 on the 18th.
    times = stop_times(("t", "A", 1, 1800), ("t", "B", 2, 2400))
    run = 24 * HOUR + 1800

    found = labels((run, "t", "A", 1, chicago(18, 0, 31)), (run, "t", "B", 1, chicago(18, 0, 39)), times=times)

    assert found == [(60.0, chicago(18, 0, 30)), (-60.0, chicago(18, 0, 40))]


def test_a_trip_filed_on_the_runs_day_that_runs_past_midnight_stays_on_that_day():
    times = stop_times(("t", "A", 1, 23 * HOUR + 3000), ("t", "B", 2, 24 * HOUR + 600))

    found = labels((23 * HOUR + 3000, "t", "B", 1, chicago(18, 0, 10)), times=times)

    assert found == [(0.0, chicago(18, 0, 10))]


def test_a_trip_that_starts_a_little_after_the_run_is_on_the_runs_day():
    times = stop_times(("t", "A", 1, 9 * HOUR + 90))

    assert labels((9 * HOUR, "t", "A", 1, chicago(17, 9, 2)), times=times)[0][0] == 30.0


def test_the_day_clocks_go_back_counts_from_noon_less_twelve_hours():
    fall_back = date(2026, 11, 1)
    times = stop_times(("t", "A", 1, 9 * HOUR))
    nine = datetime(2026, 11, 1, 15)  # 09:00 in Chicago, on standard time by then.

    assert stop_time_utc(fall_back, 9 * HOUR) == nine
    assert labels((9 * HOUR, "t", "A", 1, nine), day=fall_back, times=times) == [(0.0, nine)]


def test_a_stop_visited_twice_gets_each_visits_own_time():
    times = stop_times(("t", "B", 5, 9 * HOUR + 600), ("t", "A", 1, 9 * HOUR), ("t", "B", 3, 9 * HOUR + 300))
    seen = chicago(17, 9, 10)

    found = labels(*[(9 * HOUR, "t", "B", visit, seen) for visit in (1, 2, 3)], times=times)

    assert found == [(300.0, chicago(17, 9, 5)), (0.0, chicago(17, 9, 10)), (None, None)]


def picked(run_pids, run_trips):
    """{pid: trip} for vehicle 7's run at 100, from (rt, pid, pings) and (rt, pid, trip)."""
    reported = pl.DataFrame(
        [(rt, "7", 100, pid, pings) for rt, pid, pings in run_pids],
        schema=["rt", "vid", "stst", "pid", "pings"],
        orient="row",
    )
    trips = pl.DataFrame(
        [(rt, 100, pid, trip) for rt, pid, trip in run_trips], schema=["rt", "stst", "pid", "trip_id"], orient="row"
    )
    return dict(pick_run_trips(reported, trips).select("pid", "trip_id").iter_rows())


def test_a_pid_with_no_trip_takes_the_one_of_the_runs_most_reported_pid_that_has_one():
    trips = [("9", 1, None), ("9", 2, "two"), ("9", 3, "three")]

    assert picked([("9", 1, 90), ("9", 2, 9), ("9", 3, 1)], trips) == {1: "two", 2: "two", 3: "three"}


def test_a_run_on_two_routes_has_each_routes_own_trip_and_never_the_others():
    assert picked([("9", 1, 90), ("10", 2, 9)], [("9", 1, "nine"), ("10", 2, "ten")]) == {1: "nine", 2: "ten"}
    assert picked([("9", 1, 90), ("10", 2, 9)], [("9", 1, "nine"), ("10", 2, None)]) == {1: "nine", 2: None}


def missing(matched=(), before=(), starts=None, next_starts=None):
    return unmatched(
        starts=starts or {},
        next_starts=next_starts or {},
        matched=set(matched),
        matched_before=set(before),
        routes={"9"},
    )


def test_a_trip_is_missing_when_no_run_has_it_and_trains_are_left_out():
    starts = {("9", 9 * HOUR): [("a", None), ("b", None)], ("Red", 9 * HOUR): [("train", None)]}

    assert missing([(9 * HOUR, "a")], starts=starts) == [("9", "b", False)]


def test_a_trip_after_midnight_belongs_to_the_day_before():
    half_past = {("9", 1800): [("owl", None)]}

    assert missing(starts=half_past) == []
    assert missing(next_starts=half_past) == [("9", "owl", True)]
    assert missing([(24 * HOUR + 1800, "owl")], next_starts=half_past) == []
    # The day before's run of the same trip ID says nothing about this day's.
    assert missing(before=[(24 * HOUR + 1800, "owl")], next_starts=half_past) == [("9", "owl", True)]


def test_a_trip_after_three_that_ran_as_the_day_befores_is_not_missing():
    starts = {("9", 13_200): [("late", None)]}  # 03:40, which Bus Tracker ran as 27:40.

    assert missing(starts=starts) == [("9", "late", False)]
    assert missing(before=[(99_600, "late")], starts=starts) == []


def test_a_missing_trip_says_whether_it_may_have_run_and_if_its_route_was_heard():
    def trip(trip_id, rt, hour):
        times = {"starts_at": chicago(17, hour), "ends_at": chicago(17, hour + 1)}
        return dict.fromkeys(MISSING_SCHEMA) | {"trip_id": trip_id, "rt": rt, "stst": hour * HOUR, **times}

    rows = pl.DataFrame([trip("a", "9", 9), trip("b", "9", 12), trip("c", "10", 9)], schema=MISSING_SCHEMA)
    heard = [chicago(17, 9, 30), chicago(17, 10), chicago(17, 11, 30)]
    pings = pl.DataFrame({"rt": ["9"] * 3, "tmstmp": heard}, schema_overrides={"tmstmp": pl.Datetime("us")})
    tripless = pl.DataFrame(
        {"rt": ["9", "9"], "stst": [9 * HOUR - 60, 12 * HOUR + 60]}, schema_overrides={"stst": pl.Int32}
    )

    found = add_evidence(rows, pings, tripless)

    assert found.select("trip_id", "maybe_run", "route_pings").rows() == [
        ("a", True, 2),
        ("b", False, 0),
        ("c", False, 0),
    ]
