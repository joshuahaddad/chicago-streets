"""Tests for chicago_streets.ingest.bus_tracker.fields: Bus Tracker's time formats and sentinels."""

from datetime import datetime

from chicago_streets.ingest.bus_tracker.fields import to_utc


# 1 November 2026: clocks go back at 2:00 CDT, so 1:00-1:59 local happens twice.
# 01:30:15 is 06:30:15 UTC the first time (CDT) and 07:30:15 UTC the second (CST).
def test_a_repeated_hour_takes_the_later_reading_not_after_the_poll():
    assert to_utc("20261101 01:30:15", polled_at=datetime(2026, 11, 1, 7, 30, 40)) == datetime(2026, 11, 1, 7, 30, 15)


def test_a_repeated_hour_takes_the_first_reading_when_the_second_is_after_the_poll():
    assert to_utc("20261101 01:30:15", polled_at=datetime(2026, 11, 1, 7, 0, 0)) == datetime(2026, 11, 1, 6, 30, 15)


def test_a_repeated_hour_takes_the_first_reading_when_both_are_after_the_poll():
    assert to_utc("20261101 01:30:15", polled_at=datetime(2026, 11, 1, 6, 0, 0)) == datetime(2026, 11, 1, 6, 30, 15)


def test_a_time_skipped_in_march_is_read_as_standard_time():
    # 14 March 2027: clocks jump from 2:00 CST to 3:00 CDT, so 02:30 local never happens.
    # Read as CST (a clock that hadn't switched yet), it is 08:30 UTC.
    assert to_utc("20270314 02:30:00", polled_at=datetime(2027, 3, 14, 8, 31, 0)) == datetime(2027, 3, 14, 8, 30, 0)
