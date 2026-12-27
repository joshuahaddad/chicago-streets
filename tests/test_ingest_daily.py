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
    return key


def position(conn, key, reported_at, *, latency):
    """Store a position the request `key` brought, `latency` seconds after the bus reported it."""
    conn.execute(
        """
        INSERT INTO positions (vid, tmstmp, lat, lon, hdg, pid, rt, des, pdist, dly, tatripid, tablockid,
                               origtatripno, mode, poll_id, request_number, inserted_at)
        VALUES ('8123', %s, 41.88, -87.63, 358, 5432, '22', 'Howard', 12400, false, '1001', '22 -701', '260001', 1,
                %s, %s, %s)
        """,
        (reported_at, *key, reported_at + timedelta(seconds=latency)),
    )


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


def test_ingest_latency_is_the_seconds_from_a_report_to_its_write_on_the_day_of_the_request(conn):
    request(conn, "2026-12-01 18:00")
    midnight = datetime(2026, 12, 4, 6)  # The end of the 3rd in Chicago.
    before = request(conn, midnight - timedelta(seconds=1))
    for age in (10, 20, 30):
        position(conn, before, midnight - timedelta(seconds=age), latency=age + 1)  # Stored on the 4th.
    found = days(conn)
    columns = ("ingest_latency_p50", "ingest_latency_p90", "ingest_latency_p99")
    assert [float(found["2026-12-03"][column]) for column in columns] == [21, 29, 30.8]
    assert [found["2026-12-04"][column] for column in columns] == [None] * 3


def test_a_query_without_ingest_latency_does_not_read_positions(conn):
    def plan(columns):
        return str(conn.execute(f"EXPLAIN SELECT {columns} FROM ingest_daily").fetchall())  # noqa: S608

    assert "on positions" in plan("*")
    assert "on positions" not in plan("day, missed_minutes, redis_headroom_days")
