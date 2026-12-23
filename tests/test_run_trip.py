"""Tests for chicago_streets.labels.run_trip: the day builder of note 0008's table of each run's trip.

The feed is the shared one with a tie on route 22 at 08:15 (29,700 s) that only the pid breaks. Every ping is made up.
"""

import uuid
from datetime import date, datetime

import psycopg
import pytest
from conftest import GTFS_FILES, gtfs_zip, polled, vehicle
from test_gtfs_schedule import FETCHED_AT, FRIDAY, TIED_STOP_TIMES, TIED_TRIPS, load_tied

from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.labels.run_trip import rebuild_day

LATER = datetime(2026, 11, 21, 9)  # A second feed's fetch, after FRIDAY's service.


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


def ping(conn, *, stst, pid=5432, rt="22", day=FRIDAY, vid="8123"):
    """One position of a run on `day`, at 09:00 local. A position is one `vid` at one time."""
    record = vehicle(vid=vid, rt=rt, pid=pid, stst=stst, stsd=day.isoformat(), tmstmp=f"{day:%Y%m%d} 09:00:00")
    writer.write_request(conn, polled(record, poll_id=uuid.uuid4()))


def load_later(conn, path, **replace):
    """A second feed with the same trips, fetched at LATER. Its stops differ, so its ID does."""
    files = {
        "trips_txt": TIED_TRIPS,
        "stop_times_txt": TIED_STOP_TIMES,
        "stops_txt": GTFS_FILES["stops.txt"].replace("Example", "Other"),
        **replace,
    }
    return load_feed(conn, gtfs_zip(path, **files), published_at=None, fetched_at=LATER).feed_id


def stored(conn):
    return conn.execute(
        "SELECT stsd, rt, stst, pid, feed_id, trip_id, known_at FROM run_trip ORDER BY stsd, rt, stst, pid, known_at"
    ).fetchall()


def test_each_run_and_pid_gets_its_trip_in_the_feed_known_from_the_feeds_fetch(conn, tmp_path):
    feed = load_tied(conn, tmp_path / "a.zip")
    ping(conn, stst=29700, pid=5432)
    ping(conn, stst=29700, pid=5433, vid="8124")  # The same run reported on the tie's other pattern.
    ping(conn, stst=91200, pid=9999, vid="8126")  # One trip starts then, whatever the pid.
    ping(conn, stst=30000, vid="8127")  # No trip starts then.
    ping(conn, stst=None, vid="8125")  # Not on a run.

    result = rebuild_day(conn, FRIDAY)

    assert stored(conn) == [
        (FRIDAY, "22", 29700, 5432, feed, "6820000001", FETCHED_AT),
        (FRIDAY, "22", 29700, 5433, feed, "6820000003", FETCHED_AT),
        (FRIDAY, "22", 30000, 5432, feed, None, FETCHED_AT),
        (FRIDAY, "22", 91200, 9999, feed, "6820000002", FETCHED_AT),
    ]
    assert (result.runs, result.rows) == (3, 4)


def test_a_run_that_starts_after_midnight_gets_the_trip_the_feed_files_under_the_next_date(conn, tmp_path):
    late = "22,68201,6820000004,0,682000000701,68205432,North,1,4\n"
    load_tied(
        conn,
        tmp_path / "a.zip",
        trips_txt=TIED_TRIPS + late,
        stop_times_txt=TIED_STOP_TIMES + "6820000004,00:40:00,00:40:00,1001,1,Howard,0,0\n",
    )
    thursday = date(2026, 11, 19)
    ping(conn, stst=88800, day=thursday)  # 24:40 on Thursday is 00:40 on Friday.
    ping(conn, stst=88800, vid="8124")  # Friday's next date is a Saturday, when the service doesn't run.

    rebuild_day(conn, thursday)
    rebuild_day(conn, FRIDAY)

    assert [(stsd, stst, trip_id) for stsd, _, stst, _, _, trip_id, _ in stored(conn)] == [
        (thursday, 88800, "6820000004"),
        (FRIDAY, 88800, None),
    ]


def test_a_run_whose_pattern_starts_before_its_trips_first_stop_gets_the_trip_that_starts_just_after(conn, tmp_path):
    load_tied(
        conn,
        tmp_path / "a.zip",
        trips_txt=TIED_TRIPS + "22,68201,6820000004,0,682000000701,68205432,North,1,4\n",
        stop_times_txt=TIED_STOP_TIMES + "6820000004,09:01:00,09:01:00,1001,1,Howard,0,0\n",
    )
    ping(conn, stst=32400, pid=5432)  # 09:00, a minute before the trip's first departure.
    ping(conn, stst=32400, pid=5433, vid="8124")  # The same run reported on a pattern the trip isn't on.

    rebuild_day(conn, FRIDAY)

    assert [(pid, trip_id) for _, _, _, pid, _, trip_id, _ in stored(conn)] == [(5432, "6820000004"), (5433, None)]


def test_a_tie_no_pid_breaks_and_a_route_the_feed_lacks_have_no_trip(conn, tmp_path):
    load_tied(conn, tmp_path / "a.zip")
    ping(conn, stst=29700, pid=9999)
    ping(conn, stst=29700, rt="X9", vid="8124")

    rebuild_day(conn, FRIDAY)

    assert [(rt, trip_id) for _, rt, _, _, _, trip_id, _ in stored(conn)] == [("22", None), ("X9", None)]


def test_a_run_has_a_row_in_every_feed_covering_its_day_so_a_read_as_of_a_time_finds_the_feed_then_in_force(
    conn, tmp_path
):
    first = load_tied(conn, tmp_path / "a.zip")
    # The later feed renames the 25:20 trip, and a third feed's calendar doesn't reach FRIDAY.
    later = load_later(
        conn,
        tmp_path / "b.zip",
        trips_txt=TIED_TRIPS.replace("6820000002", "6830000002"),
        stop_times_txt=TIED_STOP_TIMES.replace("6820000002", "6830000002"),
    )
    load_feed(
        conn,
        gtfs_zip(tmp_path / "c.zip", calendar_txt=GTFS_FILES["calendar.txt"].replace("20261029", "20261201")),
        published_at=None,
        fetched_at=datetime(2026, 11, 22, 9),
    )
    ping(conn, stst=91200)

    rebuild_day(conn, FRIDAY)

    assert stored(conn) == [
        (FRIDAY, "22", 91200, 5432, first, "6820000002", FETCHED_AT),
        (FRIDAY, "22", 91200, 5432, later, "6830000002", LATER),
    ]
    as_of = "SELECT trip_id FROM run_trip WHERE known_at <= %s ORDER BY known_at DESC LIMIT 1"
    assert conn.execute(as_of, (datetime(2026, 11, 20, 15),)).fetchone() == ("6820000002",)
    assert conn.execute(as_of, (LATER,)).fetchone() == ("6830000002",)
    assert conn.execute(as_of, (datetime(2026, 11, 1),)).fetchone() is None


def test_a_rebuild_replaces_its_day_and_leaves_the_others(conn, tmp_path):
    load_tied(conn, tmp_path / "a.zip")
    monday = date(2026, 11, 23)
    ping(conn, stst=29700)
    ping(conn, stst=91200, day=monday, vid="8124")
    rebuild_day(conn, FRIDAY)
    rebuild_day(conn, monday)
    before = stored(conn)
    conn.execute("UPDATE run_trip SET trip_id = NULL")

    rebuild_day(conn, FRIDAY)

    assert [(stsd, trip_id) for stsd, _, _, _, _, trip_id, _ in stored(conn)] == [
        (FRIDAY, "6820000001"),
        (monday, None),
    ]
    assert len(before) == 2


def test_a_day_no_feed_covers_has_no_rows(conn):
    ping(conn, stst=29700)

    result = rebuild_day(conn, FRIDAY)

    assert stored(conn) == []
    assert (result.runs, result.rows) == (1, 0)
