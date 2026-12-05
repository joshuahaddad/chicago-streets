"""Tests for chicago_streets.ingest.utils: fields from JSON records and GTFS's CSV text, and service settings."""

import logging
from datetime import date

import httpx
import pytest

from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.utils import (
    ServiceSettings,
    configure_logging,
    optional_int,
    parse_date,
    parse_time,
    read_service_settings,
    text,
)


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


def test_service_settings_come_from_the_environment():
    settings = read_service_settings({"DATABASE_URL": "postgresql://example", "REDIS_URL": "redis://example"})

    assert settings == ServiceSettings(database_url="postgresql://example", redis_url="redis://example")


@pytest.mark.parametrize("missing", ["DATABASE_URL", "REDIS_URL"])
def test_a_missing_service_setting_is_named(missing):
    environ = {"DATABASE_URL": "postgresql://example", "REDIS_URL": "redis://example"}
    del environ[missing]

    with pytest.raises(ConfigurationError, match=f"{missing}: not set"):
        read_service_settings(environ)


def test_the_logging_the_processes_set_up_never_writes_a_request_url(caplog):
    # A Bus Tracker URL holds the API key, and httpx logs every request's URL at INFO.
    configure_logging()
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))

    with caplog.at_level(logging.INFO):
        http.get("https://example.invalid/getvehicles", params={"key": "fake-key"})

    assert "fake-key" not in caplog.text
