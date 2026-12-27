"""The `ingest_daily` view: one row per complete Chicago day of requests."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from chicago_streets.ingest.utils import CHICAGO

MINUTES = 24 * 60


@pytest.fixture
def conn(database):
    with psycopg.connect(database, row_factory=dict_row) as connection:
        yield connection


def request(conn, started_at, *, call="getvehicles", error=None, body=None):
    """Log one request that started at `started_at` (naive UTC), with its body if it has one."""
    key = (uuid4(), 1)
    conn.execute(
        """
        INSERT INTO request_log (poll_id, request_number, call, params, error, request_start_time, request_end_time)
        VALUES (%s, %s, %s, '{}', %s, %s, %s)
        """,
        (*key, call, error, started_at, started_at),
    )
    if body is not None:
        conn.execute("INSERT INTO raw_body VALUES (%s, %s, %s)", (*key, body))


def days(conn):
    """The view's rows by day, as ISO strings."""
    return {row["day"].isoformat(): row for row in conn.execute("SELECT * FROM ingest_daily").fetchall()}


def test_a_day_with_no_requests_has_a_row_that_missed_every_minute(conn):
    request(conn, "2026-12-01 18:00")
    row = days(conn)["2026-12-02"]
    assert (row["missed_minutes"], row["requests"], row["received_gb"]) == (MINUTES, 0, 0)
    assert row["redis_headroom_days"] is None


def test_the_days_run_from_the_day_after_the_first_request_to_yesterday(conn):
    today = datetime.now(CHICAGO).date()
    request(conn, "2026-12-01 18:00")
    request(conn, datetime.now(UTC).replace(tzinfo=None))
    found = days(conn)
    assert (min(found), max(found)) == ("2026-12-02", (today - timedelta(days=1)).isoformat())


def test_a_request_belongs_to_the_chicago_day_it_started(conn):
    request(conn, "2026-12-01 18:00")
    request(conn, "2026-12-04 05:59:59")  # 23:59:59 on the 3rd in Chicago.
    request(conn, "2026-12-04 06:00:00")
    found = days(conn)
    assert (found["2026-12-03"]["requests"], found["2026-12-04"]["requests"]) == (1, 1)


def test_a_minute_is_covered_only_by_a_getvehicles_request_that_succeeded(conn):
    request(conn, "2026-12-01 18:00")
    request(conn, "2026-12-03 18:00:01")
    request(conn, "2026-12-03 18:00:31")  # The same minute.
    request(conn, "2026-12-03 18:01", error="Transient")
    request(conn, "2026-12-03 18:02", call="getpatterns")
    row = days(conn)["2026-12-03"]
    assert (row["missed_minutes"], row["requests"], row["failed_requests"]) == (MINUTES - 1, 4, 1)


@pytest.mark.parametrize(("day", "minutes"), [("2026-03-08", 23 * 60), ("2026-11-01", 25 * 60)])
def test_a_day_the_clocks_change_has_its_own_number_of_minutes(conn, day, minutes):
    request(conn, "2026-03-01 18:00")
    assert days(conn)[day]["missed_minutes"] == minutes


def test_sizes_count_every_call_and_redis_headroom_only_getvehicles(conn):
    request(conn, "2026-12-01 18:00")
    request(conn, "2026-12-03 18:00", body=b"x" * 4_000_000)  # Compresses to almost nothing.
    request(conn, "2026-12-03 18:00", call="getpredictions", body=os.urandom(2_000_000))  # Doesn't compress.
    row = days(conn)["2026-12-03"]
    sizes = [float(row[column]) for column in ("received_gb", "positions_received_gb", "stored_body_gb")]
    assert sizes == [0.006, 0.004, 0.002]
    assert float(row["redis_headroom_days"]) == pytest.approx(4 * 1024**3 / (4_000_000 * 2.70), abs=0.01)
