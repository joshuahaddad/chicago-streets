"""Tests of the `arrivals` labels of a rebuilt recorded day: Thursday 2026-12-10, a full day of the poller's positions.

CTA's data isn't kept in the repo, so these run only when `ARRIVALS_RECORDED_DATABASE` names a scratch database
holding a copy of that day's positions, every pattern version and point, and `request_log` with the getpatterns
bodies, migrated to head. They rebuild the day there, so it must never be the live database. Without it they
are skipped.
"""

import os
from datetime import date, datetime

import psycopg
import pytest
from test_arrivals import LABELS

from chicago_streets.labels.departure_seen import rebuild_day

RECORDED = os.environ.get("ARRIVALS_RECORDED_DATABASE")
DAY = date(2026, 12, 10)

pytestmark = pytest.mark.skipif(RECORDED is None, reason="ARRIVALS_RECORDED_DATABASE isn't set")


@pytest.fixture(scope="module")
def conn():
    assert RECORDED is not None
    with psycopg.connect(RECORDED, autocommit=True) as connection:
        rebuild_day(connection, DAY)
        connection.execute(f"CREATE TEMP VIEW labels AS {LABELS}")  # noqa: S608 - the test's own SQL
        yield connection


def digest(conn):
    return conn.execute(
        "SELECT count(*), md5(string_agg(a::text, '|' ORDER BY stsd, vid, stst, stpid, visit)) FROM labels a "
        "WHERE stsd = %s",
        (DAY,),
    ).fetchone()


def test_a_second_rebuild_of_the_day_stores_the_same_rows(conn):
    before = digest(conn)

    rebuild_day(conn, DAY)

    assert digest(conn) == before
    assert before[0] > 1_000_000


def test_departures_never_decrease_along_a_pattern_within_a_run(conn):
    backwards = conn.execute(
        """
        SELECT count(*) FROM (
            SELECT departed_at < lag(departed_at) OVER (PARTITION BY vid, stst, pid ORDER BY seq) AS back
            FROM labels WHERE stsd = %s
        ) s WHERE back
        """,
        (DAY,),
    ).fetchone()
    assert backwards == (0,)


def test_only_the_stop_route_43_visits_twice_has_a_second_visit(conn):
    second = conn.execute("SELECT DISTINCT pid, stpid FROM labels WHERE stsd = %s AND visit > 1", (DAY,)).fetchall()
    assert second == [(8180, "8010")]


def test_the_runs_one_pid_change_has_one_row_at_the_stop_on_both_patterns_on_the_new_pid(conn):
    # Bus 4396's run at 04:00 changed from 3936 (south to Harrison) to 246 (north to Howard) at their shared
    # terminal, after an hour with no ping.
    rows = conn.execute(
        """
        SELECT pid, seq, visit, bracket_s FROM labels
        WHERE stsd = %s AND vid = '4396' AND stst = 14400 AND stpid = '15895'
        """,
        (DAY,),
    ).fetchall()
    assert rows == [(246, 1, 1, 3893.0)]


def test_every_stop_event_of_the_day_is_backfilled_with_no_pattern_gap(conn):
    # The first pattern fetch was on 2026-12-14.
    assert conn.execute(
        "SELECT DISTINCT pattern_backfilled, pattern_gap_s FROM labels WHERE stsd = %s", (DAY,)
    ).fetchall() == [(True, None)]


def test_runs_that_drive_to_their_first_stop_under_the_trip_are_labeled_from_that_stop(conn):
    # Bus 4364 reported its 18:58 trip from 30,403 ft, falling to 0, and bus 8391 its 16:47 trip from 3,925 ft.
    # Each one's first label is its pattern's first stop: 4524's seq 1 and 1970's seq 3.
    first = conn.execute(
        """
        SELECT DISTINCT ON (vid) vid, pid, seq FROM labels
        WHERE stsd = %s AND (vid, stst) IN (('4364', 68280), ('8391', 60420)) ORDER BY vid, departed_at
        """,
        (DAY,),
    ).fetchall()
    assert first == [("4364", 4524, 1), ("8391", 1970, 3)]


def test_pings_not_where_their_pdist_says_are_set_aside_and_a_creep_at_the_terminal_is_not_the_start(conn):
    rows = conn.execute(
        """
        SELECT vid, seq, departed_at, bracket_s FROM labels
        WHERE stsd = %s AND (vid, stst, seq) IN (('7946', 57060, 1), ('1171', 71790, 1), ('8214', 43680, 196),
                                                 ('8625', 63480, 1))
        ORDER BY vid
        """,
        (DAY,),
    ).fetchall()
    assert rows == [
        # A stale 0 ft, 5,000 ft up the route after 6 minutes quiet, is set aside: the bus left at its last ping there.
        ("1171", 1, datetime(2026, 12, 11, 1, 59, 50), 390.0),
        # The pings at 0 ft eight miles away are set aside, and the bus leaves from the terminal.
        ("7946", 1, datetime(2026, 12, 10, 21, 52, 21), 41.0),
        # After 33 minutes quiet, a ping repeating 42,232 ft miles on is set aside: the stops between share the gap.
        ("8214", 196, datetime(2026, 12, 10, 19, 13, 10, 415577), 1999.0),
        # Creeping 90-123 ft at the terminal and going back to 0 ft for 28 minutes isn't the start.
        ("8625", 1, datetime(2026, 12, 11, 0, 14, 29), 42.0),
    ]
