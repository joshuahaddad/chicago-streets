"""Each run's scheduled trip, in each feed that covers its day: the `run_trip` table, rebuilt one service day at a time.

Note 0008's second table of derived facts. A run is a route (`rt`), a service day (`stsd`) and a scheduled start
(`stst`), as Bus Tracker sends them. `rebuild_day` reads the runs the day's positions name, with each pattern
(`pid`) a run reported, and picks each one's trip in every loaded feed whose service dates cover the day
(`pick_trips`, note 0009). `trip_id` is null when no single trip matches. `known_at` is when the feed was fetched,
so a run's trip as known at a time is its row with the newest `known_at` at or before then.
"""

from datetime import date, timedelta

import psycopg

from chicago_streets.ingest.gtfs.schedule import pick_trips, stop_time_utc, trip_starts
from chicago_streets.labels.departure_seen import DayResult
from chicago_streets.labels.labeller import WINDOW

RUNS = """
    SELECT DISTINCT rt, stst, pid FROM positions
    WHERE tmstmp >= %s AND tmstmp < %s AND stsd = %s AND stst IS NOT NULL
"""
FEEDS = "SELECT feed_id, fetched_at FROM gtfs_feed WHERE %s BETWEEN first_service_date AND last_service_date"
DELETE_DAY = "DELETE FROM run_trip WHERE stsd = %s"
COPY_ROWS = "COPY run_trip (stsd, rt, stst, pid, feed_id, trip_id, known_at) FROM STDIN"

type Row = tuple[date, str, int, int, str, str | None, object]


def day_rows(conn: psycopg.Connection, stsd: date) -> tuple[int, list[Row]]:
    """The runs of service day `stsd`, counted, and their `run_trip` rows: one for each run, pid and feed."""
    start = stop_time_utc(stsd, 0)
    runs = conn.execute(RUNS, (start, start + WINDOW, stsd)).fetchall()
    rows: list[Row] = []
    for feed_id, fetched_at in conn.execute(FEEDS, (stsd,)).fetchall():
        trips = pick_trips(
            runs,
            starts=trip_starts(conn, feed_id=feed_id, service_date=stsd),
            next_starts=trip_starts(conn, feed_id=feed_id, service_date=stsd + timedelta(days=1)),
        )
        rows += [(stsd, rt, stst, pid, feed_id, trips[rt, stst, pid], fetched_at) for rt, stst, pid in runs]
    return len({(rt, stst) for rt, stst, _ in runs}), rows


def rebuild_day(conn: psycopg.Connection, stsd: date) -> DayResult:
    """Pick every trip of service day `stsd` and replace that day in `run_trip`, in one transaction.

    The block commits only when no transaction is open on `conn`, so the connection is autocommit.
    """
    runs, rows = day_rows(conn, stsd)
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(DELETE_DAY, (stsd,))
        with cursor.copy(COPY_ROWS) as copy:
            for row in rows:
                copy.write_row(row)
    return DayResult(runs=runs, rows=len(rows))
