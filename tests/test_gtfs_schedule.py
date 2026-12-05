"""Reading the schedule in force: which feed covers a date as known at a time, and stop times as UTC (note 0003)."""

from datetime import date, datetime

import psycopg
import pytest
from conftest import GTFS_FILES, gtfs_zip

from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.ingest.gtfs.schedule import feed_in_force, stop_time_utc

CALENDAR_HEADER = GTFS_FILES["calendar.txt"].splitlines()[0]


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
