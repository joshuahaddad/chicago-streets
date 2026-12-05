"""Tests for chicago_streets.ingest.utils: reading fields from a decoded JSON record, and from GTFS's CSV text."""

from datetime import date

import pytest

from chicago_streets.ingest.utils import optional_int, parse_date, parse_time, text


def test_text_turns_a_value_into_text():
    assert text({"rt": 22}, "rt") == "22"


def test_text_refuses_a_json_null_rather_than_writing_none():
    with pytest.raises(ValueError, match="rt: null"):
        text({"rt": None}, "rt")


def test_text_refuses_a_missing_field():
    with pytest.raises(KeyError):
        text({}, "rt")


def test_optional_int_is_none_when_absent_and_converts_when_present():
    assert optional_int({}, "blk") is None
    assert optional_int({"blk": "701"}, "blk") == 701


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("08:15:00", 29700), ("8:15:00", 29700), ("25:30:00", 91800), ("", None)],
)
def test_a_stop_time_is_seconds_from_the_start_of_the_service_day(text, seconds):
    assert parse_time(text) == seconds


def test_a_service_date_is_read_from_yyyymmdd():
    assert (parse_date("20261029"), parse_date("")) == (date(2026, 10, 29), None)
