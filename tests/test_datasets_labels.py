"""Tests for chicago_streets.datasets.labels: a day's labels from Postgres, and predictions joined to them."""

from datetime import date, datetime, timedelta

import polars as pl
import psycopg
import pytest

from chicago_streets.datasets import labels

DAY = date(2026, 11, 28)
VID, STST, PID = "9001", 40001, 5432
VERSION = datetime(2026, 11, 1)
T0 = datetime(2026, 11, 28, 18, 0)
# The run's pattern: stop A, B, and A again, as route 43 passes a stop twice.
STOPS = ((1, "A"), (2, "B"), (3, "A"))


def at(minutes=0, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


# load


@pytest.fixture
def conn(database):
    """An autocommit connection to a database holding the run's pattern, for its labels to reference."""
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO pattern_version VALUES (%s, %s, %s, %s, 'Northbound', NULL, 10000)",
            (PID, VERSION, VERSION, "0" * 64),
        )
        for seq, stpid in STOPS:
            connection.execute(
                "INSERT INTO pattern_point VALUES (%s, %s, %s, 'S', %s, %s, 41.88, -87.63, %s)",
                (PID, VERSION, seq, stpid, f"Stop {stpid}", seq * 1000),
            )
        yield connection


def store_label(conn, *, stsd=DAY, stpid, visit=1, departed, arrived=None, bracket_s=30.0, gap_s=None):
    """The run's label at `stpid` (`visit` picks which, for A)."""
    seq = [s for s, p in STOPS if p == stpid][visit - 1]
    conn.execute(
        "INSERT INTO arrivals VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)",
        (stsd, VID, STST, stpid, visit, PID, VERSION, seq, arrived, departed, bracket_s, gap_s),
    )


def test_load_reads_the_days_labels(conn):
    store_label(conn, stpid="A", departed=at(5), arrived=at(4, 30.5), bracket_s=20.0, gap_s=3600.0)
    store_label(conn, stpid="B", departed=at(9))
    store_label(conn, stsd=DAY + timedelta(days=1), stpid="B", departed=at(9) + timedelta(days=1))

    frame = labels.load(conn, DAY)

    assert frame.schema == pl.Schema(
        {
            "stsd": pl.Date,
            "vid": pl.String,
            "stst": pl.Int32,
            "stpid": pl.String,
            "departed_at": pl.Datetime("us"),
            "arrived_at": pl.Datetime("us"),
            "bracket_s": pl.Float64,
            "pattern_gap_s": pl.Float64,
        }
    )
    assert frame.sort("stpid").rows() == [
        (DAY, VID, STST, "A", at(5), at(4, 30.5), 20.0, 3600.0),
        (DAY, VID, STST, "B", at(9), None, 30.0, None),
    ]


def test_load_of_a_day_with_no_labels_is_an_empty_frame_with_the_same_columns(conn):
    frame = labels.load(conn, DAY)

    assert frame.is_empty()
    assert frame.schema == labels.SCHEMA
