"""Tests for chicago_streets.labels.departure_seen: the day builder of note 0008's table.

The replay itself is tested in test_replay.py. Every pattern and ping here is made up.
"""

from datetime import datetime, timedelta

import psycopg
import pytest
from test_arrivals import DAY, PID, fetch, run_positions
from test_arrivals import rebuild as rebuild_arrivals
from test_arrivals import stored as stored_arrivals

from chicago_streets.labels.departure_seen import rebuild_day

LAG = timedelta(seconds=14)  # From a ping's time to its commit, unless a test moves one.
VERSION = datetime(2026, 12, 16, 13)
COLUMNS = (
    "stsd, vid, stst, stpid, visit, pid, version_first_seen, seq, arrived_at, departed_at, bracket_s, "
    "pattern_gap_s, pattern_backfilled"
)


def at(clock):
    """`clock` (HH:MM:SS, UTC) on DAY."""
    return datetime.fromisoformat(f"{DAY} {clock}")


@pytest.fixture
def run(database):
    """One run on DAY from 13:00 UTC, on a pattern fetched before and after it, each ping committed LAG after."""
    run_positions(database, vid="8001", stst=25200, start="07:00:00")
    fetch(database, at("12:00:00"), asked=[PID], held=[PID], first_positions={PID: VERSION - timedelta(hours=2)})
    fetch(database, at("16:00:00"), asked=[PID], held=[PID])
    commit(database, "tmstmp + %s", LAG)
    return database


def commit(conninfo, expression, *parameters):
    """Set when positions were committed: the writer stamps them with the time the test ran."""
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute(f"UPDATE positions SET inserted_at = {expression}", parameters)  # noqa: S608 - the test's own SQL


def rebuild(conninfo, day=DAY):
    with psycopg.connect(conninfo, autocommit=True) as conn:
        return rebuild_day(conn, day)


def seen(conninfo):
    """(stpid, known_at, departed_at) per row, in the order it became known."""
    with psycopg.connect(conninfo) as conn:
        return conn.execute("SELECT stpid, known_at, departed_at FROM departure_seen ORDER BY known_at, seq").fetchall()


def newest(conninfo):
    """Each departure's newest row that isn't withdrawn, as `arrivals` stores a departure."""
    with psycopg.connect(conninfo) as conn:
        return conn.execute(f"""
            SELECT {COLUMNS} FROM (
                SELECT DISTINCT ON (stsd, vid, stst, stpid, visit) * FROM departure_seen
                ORDER BY stsd, vid, stst, stpid, visit, known_at DESC
            ) AS d WHERE departed_at IS NOT NULL ORDER BY stsd, vid, stst, departed_at
        """).fetchall()  # noqa: S608 - the test's own columns


def test_a_departure_is_stored_once_at_the_commit_of_the_ping_that_revealed_it(run):
    result = rebuild(run)

    # Pings every 30 s from 13:00:00 at 0, 0, 600, 1,400, 2,100 and 3,100 ft; stops every 1,000 ft from 0.
    assert seen(run) == [
        ("9101", at("13:01:14"), at("13:00:30")),
        ("9102", at("13:01:44"), at("13:01:15")),
        ("9103", at("13:02:14"), at("13:01:55.714286")),
        ("9104", at("13:02:44"), at("13:02:27")),
    ]
    assert (result.runs, result.rows) == (1, 4)


def test_each_departure_s_newest_row_is_its_arrivals_row(run):
    run_positions(run, vid="8002", stst=32400, start="09:00:00")
    commit(run, "tmstmp + %s + CASE WHEN pdist = 600 THEN interval '10 minutes' ELSE interval '0' END", LAG)
    rebuild_arrivals(run)

    result = rebuild(run)

    assert newest(run) == stored_arrivals(run)
    # The late pings revised departures, so there are more rows than departures.
    assert result.rows > len(stored_arrivals(run)) == 8


def test_a_ping_committed_late_revises_the_departures_beside_it_as_later_rows(run):
    commit(run, "tmstmp + %s + CASE WHEN pdist = 600 THEN interval '10 minutes' ELSE interval '0' END", LAG)

    rebuild(run)

    # Until the ping at 600 ft is known, the first two stops are interpolated from 0 ft straight to 1,400 ft. Once
    # it is, the second stop's departure moves, and the first's keeps its time between a closer pair of pings.
    assert seen(run) == [
        ("9101", at("13:01:44"), at("13:00:30")),
        ("9102", at("13:01:44"), at("13:01:12.857143")),
        ("9103", at("13:02:14"), at("13:01:55.714286")),
        ("9104", at("13:02:44"), at("13:02:27")),
        ("9101", at("13:11:14"), at("13:00:30")),
        ("9102", at("13:11:14"), at("13:01:15")),
    ]


def test_a_version_fetched_later_withdraws_the_departures_of_pings_in_its_gap(run):
    # The pattern was last fetched unchanged at 13:01:10, and a new version first at 13:20: the run's last three
    # pings fall between.
    later = at("13:20:00")
    with psycopg.connect(run, autocommit=True) as conn:
        conn.execute("UPDATE pattern_version SET last_seen = %s WHERE pid = %s", (at("13:01:10"), PID))
        conn.execute(
            """
            INSERT INTO pattern_version (pid, first_seen, last_seen, content_hash, rtdir, ln)
            SELECT pid, %s, %s, repeat('0', 64), rtdir, ln FROM pattern_version WHERE pid = %s
            """,
            (later, later, PID),
        )

    rebuild(run)

    rows = seen(run)
    assert rows[:4] == [
        ("9101", at("13:01:14"), at("13:00:30")),
        ("9102", at("13:01:44"), at("13:01:15")),
        ("9103", at("13:02:14"), at("13:01:55.714286")),
        ("9104", at("13:02:44"), at("13:02:27")),
    ]
    assert sorted(rows[4:]) == [("9102", later, None), ("9103", later, None), ("9104", later, None)]
    assert [r[9] for r in newest(run)] == [at("13:00:30")]


def test_a_rebuild_of_a_day_is_idempotent_and_leaves_other_days_alone(run):
    rebuild(run)
    with psycopg.connect(run, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at) "
            "VALUES ('2026-12-15', '8001', 25200, '9101', 1, '2026-12-15 13:00')"
        )
    before = seen(run)

    rebuild(run)

    assert seen(run) == before
    assert len(before) == 5
