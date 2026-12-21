"""Tests for chicago_streets.datasets.cta_predictions: one service day of CTA's predictions, read from the stored
bodies. Against a real Postgres."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import psycopg
import pytest
from conftest import prediction, prediction_body, store_cta

from chicago_streets.datasets import cta_predictions

# conftest's `prediction()` is bus 9001 on run 40001 of 28 November 2026 (CST, UTC-6: the service day starts at
# 06:00 UTC), on route 22.
DAY = date(2026, 11, 28)
DAY_START = datetime(2026, 11, 28, 6, 0)
T0 = datetime(2026, 11, 28, 18, 0)


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


# The columns `load` reads, typed as the query has them.
SCHEMA = pl.Schema(
    {
        "made_at": pl.Datetime("us"),
        "vid": pl.String,
        "stsd": pl.Date,
        "stst": pl.Int32,
        "stpid": pl.String,
        "rt": pl.String,
        "predicted_at": pl.Datetime("us"),
    }
)


def at(minutes=0, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


def cta(stpid, predicted):
    """CTA's prediction that bus 9001 reaches `stpid` at `predicted`, with `prdtm` in milliseconds as CTA sends it."""
    return prediction(stpid=stpid, prdtm=str(int(predicted.replace(tzinfo=UTC).timestamp() * 1000)))


def predict(conn, *predictions, made_at, error=None):
    store_cta(conn, prediction_body(*predictions), started=made_at, error=error)


def rows(frame, *columns):
    """`columns` of each row, ordered by when the prediction was made, its stop and its time."""
    return frame.sort("made_at", "stpid", "predicted_at").select(columns).rows()


def test_a_prediction_is_held_at_its_requests_start_and_read_from_the_body(conn, database):
    predict(conn, cta("9101", at(6)), cta("9102", at(9, 0.25)), made_at=at(0, 1.5))

    frame = cta_predictions.load(database, DAY)

    assert frame.schema == pl.Schema(
        {
            "made_at": pl.Datetime("us"),
            "vid": pl.String,
            "stsd": pl.Date,
            "stst": pl.Int32,
            "stpid": pl.String,
            "rt": pl.String,
            "predicted_at": pl.Datetime("us"),
        }
    )
    assert frame.sort("stpid").rows() == [
        (at(0, 1.5), "9001", DAY, 40001, "9101", "22", at(6)),
        (at(0, 1.5), "9001", DAY, 40001, "9102", "22", at(9, 0.25)),
    ]


def test_a_request_with_an_error_is_left_out_whatever_its_body(conn, database):
    # As CTA answered before the client knew "No arrival times": the other buses' predictions are in the body.
    predict(conn, cta("B", at(6)), made_at=at(0), error="RequestRejected")
    store_cta(conn, b"<html>502 Bad Gateway</html>", started=at(1), error="Transient")
    store_cta(conn, b'{"bustime-response": ', started=at(2), error="MalformedResponse")
    predict(conn, cta("B", at(7)), made_at=at(3))

    frame = cta_predictions.load(database, DAY)

    assert rows(frame, "made_at") == [(at(3),)]


def test_a_prediction_missing_a_field_it_needs_or_with_one_of_the_wrong_type_is_left_out(conn, database):
    predict(
        conn,
        cta("B", at(6)),
        prediction(stpid="B", stst=None),
        prediction(stpid="B", stst="forty"),
        prediction(stpid="B", stsd=None),
        prediction(stpid="B", stsd="11/28/2026"),
        prediction(stpid="B", prdtm=None),
        prediction(stpid="B", prdtm="99999999999999999999"),
        prediction(stpid=None),
        prediction(vid=None),
        made_at=at(0),
    )

    frame = cta_predictions.load(database, DAY)

    assert rows(frame, "stpid", "predicted_at") == [("B", at(6))]


def test_only_the_days_runs_in_its_window_are_read(conn, database):
    other_day = prediction_body(prediction(stsd="2026-11-27", stpid="1"), prediction(stpid="2"))
    store_cta(conn, other_day, started=DAY_START + timedelta(hours=1))  # Only stpid 2 is the day's.
    store_cta(conn, prediction_body(prediction(stpid="3")), started=DAY_START - timedelta(seconds=1))
    store_cta(conn, prediction_body(prediction(stpid="4")), started=DAY_START + timedelta(hours=30))
    store_cta(conn, prediction_body(prediction(stpid="5")), started=DAY_START + timedelta(hours=2), call="getvehicles")
    store_cta(conn, prediction_body(errors=[{"vid": "1", "msg": "No data found for parameter"}]), started=DAY_START)

    frame = cta_predictions.load(database, DAY)

    assert rows(frame, "stpid") == [("2",)]


def test_a_day_with_no_predictions_is_an_empty_frame_with_the_same_columns(conn, database):
    frame = cta_predictions.load(database, DAY)

    assert frame.is_empty()
    assert frame.schema == SCHEMA
