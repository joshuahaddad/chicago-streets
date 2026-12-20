"""Tests for ingest.bus_tracker.writer: one request into Postgres as one transaction, replays adding nothing."""

import dataclasses
import uuid

import psycopg
import pytest
from conftest import ARGS, POLL, polled, vehicle

from chicago_streets.ingest.bus_tracker.writer import write_request

LATER_POLL = uuid.UUID("00000000-0000-5000-8000-000000000002")


def counts(conninfo):
    """Rows in each table the writer fills."""
    with psycopg.connect(conninfo) as conn:
        return {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed table names
            for table in ("request_log", "raw_body", "positions")
        }


def write(conninfo, request):
    with psycopg.connect(conninfo) as conn:
        write_request(conn, request)


def test_a_replayed_request_adds_no_rows(database):
    request = polled(vehicle(vid="8123"), vehicle(vid="8124"))

    write(database, request)
    write(database, request)

    assert counts(database) == {"request_log": 1, "raw_body": 1, "positions": 2}


def test_a_position_two_polls_saw_is_stored_once_under_the_first(database):
    write(database, polled(vehicle(vid="8123"), poll_id=POLL))
    write(database, polled(vehicle(vid="8123"), poll_id=LATER_POLL))

    with psycopg.connect(database) as conn:
        stored = conn.execute("SELECT vid, poll_id FROM positions").fetchall()
    assert stored == [("8123", POLL)]
    assert counts(database) == {"request_log": 2, "raw_body": 2, "positions": 1}


def test_a_request_with_no_body_is_logged_without_one(database):
    timed_out = polled()
    record = dataclasses.replace(timed_out.record, raw=None, http_status=None, error="Transient", parsed=())

    write(database, dataclasses.replace(timed_out, record=record))

    with psycopg.connect(database) as conn:
        logged = conn.execute("SELECT http_status, error, params FROM request_log").fetchall()
    assert logged == [(None, "Transient", dict(ARGS.params))]
    assert counts(database) == {"request_log": 1, "raw_body": 0, "positions": 0}


def test_a_write_that_fails_leaves_no_rows(database):
    # Postgres refuses a NUL byte in text, so the position insert fails after the log row and the body.
    request = polled(vehicle(vid="8123"), vehicle(vid="8124", rt="2\x002"))

    with pytest.raises(psycopg.DataError):
        write(database, request)

    assert counts(database) == {"request_log": 0, "raw_body": 0, "positions": 0}
