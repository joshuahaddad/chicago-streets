"""Tests for chicago_streets.evaluation.predictions: CTA's predictions loaded from their stored bodies."""

from datetime import date, datetime, timedelta

import psycopg
import pytest
from conftest import FIXTURES, prediction, prediction_body, store_cta

from chicago_streets.evaluation import predictions


@pytest.fixture
def conn(database):
    """An autocommit connection with an empty `predictions` table."""
    with psycopg.connect(database, autocommit=True) as connection:
        predictions.create(connection)
        yield connection


# The fixture's three predictions for bus 9001 on run 40001 of 2026-11-28, made at 18:41:11 UTC.
CTA_BODY = (FIXTURES / "predictions_vid_9001_99999.json").read_bytes()
CTA_DAY = date(2026, 11, 28)


def loaded(conn):
    return conn.execute(
        "SELECT predictor, made_at, vid, stsd, stst, stpid, predicted_at FROM predictions ORDER BY predicted_at"
    ).fetchall()


def test_ctas_predictions_are_read_from_the_stored_body_and_held_at_the_requests_start(conn):
    made_at = datetime(2026, 11, 28, 18, 41, 12)
    store_cta(conn, CTA_BODY, started=made_at)

    count = predictions.load_cta(conn, CTA_DAY)

    run = ("cta", made_at, "9001", CTA_DAY, 40001)
    assert count == 3
    assert loaded(conn) == [
        (*run, "9101", datetime(2026, 11, 28, 18, 41, 50)),
        (*run, "9102", datetime(2026, 11, 28, 18, 45, 11)),
        (*run, "9103", datetime(2026, 11, 28, 18, 49, 41)),
    ]


def test_only_the_days_runs_in_its_window_are_loaded(conn):
    start = datetime(2026, 11, 28, 6, 0)  # Midnight in Chicago starts service day 2026-11-28.
    other_day = prediction_body(prediction(stsd="2026-11-27", stpid="1"), prediction(stpid="2"))
    store_cta(conn, other_day, started=start + timedelta(hours=1))  # Only stpid 2 is the day's.
    store_cta(conn, prediction_body(prediction(stpid="3")), started=start - timedelta(seconds=1))
    store_cta(conn, prediction_body(prediction(stpid="4")), started=start + timedelta(hours=30))
    store_cta(conn, prediction_body(prediction(stpid="5")), started=start + timedelta(hours=2), call="getvehicles")
    store_cta(conn, prediction_body(errors=[{"vid": "1", "msg": "No data found for parameter"}]), started=start)

    predictions.load_cta(conn, CTA_DAY)

    assert [row[5] for row in loaded(conn)] == ["2"]
