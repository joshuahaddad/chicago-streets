"""Reading the schedule in force: which loaded feed applies, and its stop times as UTC.

The rules are in docs/design/0003-gtfs-schedule.md. `feed_in_force` picks, for an observation at a
time on a service date, the newest feed fetched at or before that time whose service dates cover the
date, so a feature rebuilt later sees the schedule the service had live. `stop_time_utc` turns a
stop time (seconds from the start of a service day) into naive UTC.
"""

from datetime import UTC, date, datetime, time, timedelta

import psycopg

from chicago_streets.ingest.utils import CHICAGO

# GTFS counts a service day's times from noon minus 12 hours, local time, which is right on the days
# clocks change: noon is never skipped or repeated.
NOON = time(12)
TWELVE_HOURS = timedelta(hours=12)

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
