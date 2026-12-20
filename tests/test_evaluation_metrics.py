"""Tests for chicago_streets.evaluation.metrics: which label a prediction is scored against, what's left out, the
slices and the metrics, for any predictor and for CTA's. Against a real Postgres."""

from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from conftest import polled, prediction, prediction_body, store_cta, vehicle

from chicago_streets.evaluation import predictions
from chicago_streets.evaluation.metrics import (
    ALREADY_ARRIVED,
    ALREADY_DEPARTED,
    BEYOND_HORIZON,
    NO_ARRIVAL,
    NO_LABEL,
    PATTERN_GAP,
    REASONS,
    Metrics,
    Target,
    score,
)
from chicago_streets.evaluation.predictions import Predicted
from chicago_streets.ingest import writer

# conftest's `vehicle()` is bus 8123 on pid 5432, route 22, run 29700 of 20 November 2026 (CST, UTC-6), at
# 14:15:30 UTC: the position that gives pid 5432 its route.
DAY = date(2026, 11, 20)
VID, STST, PID = "8123", 29700, 5432
VERSION = datetime(2026, 11, 1)
T0 = datetime(2026, 11, 20, 14, 0)  # 08:00 in Chicago.
# The pattern: stop A at seq 1 (the first stop), B at 2, and A again at 3, as route 43 passes a stop twice.
STOPS = ((1, "A"), (2, "B"), (3, "A"))


@pytest.fixture
def conn(database):
    """An autocommit connection to a database holding the pattern, its route and an empty `predictions` table."""
    with psycopg.connect(database, autocommit=True) as connection:
        writer.write_request(connection, polled(vehicle()))
        connection.execute(
            "INSERT INTO pattern_version VALUES (%s, %s, %s, %s, 'Northbound', NULL, 10000)",
            (PID, VERSION, VERSION, "0" * 64),
        )
        for seq, stpid in STOPS:
            connection.execute(
                "INSERT INTO pattern_point VALUES (%s, %s, %s, 'S', %s, %s, 41.88, -87.63, %s)",
                (PID, VERSION, seq, stpid, f"Stop {stpid}", seq * 1000),
            )
        predictions.create(connection)
        yield connection


def label(conn, *, stpid="B", visit=1, departed, arrived=None, bracket_s=30.0, gap_s=None):
    """A label for bus VID on run STST, at `stpid`'s seq on the pattern (`visit` picks which, for A)."""
    seq = [s for s, p in STOPS if p == stpid][visit - 1]
    conn.execute(
        "INSERT INTO arrivals VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)",
        (DAY, VID, STST, stpid, visit, PID, VERSION, seq, arrived, departed, bracket_s, gap_s),
    )


def predict(conn, *rows, predictor="model"):
    """Predictions as (made_at, stpid, predicted_at)."""
    predictions.add(
        conn,
        [
            Predicted(predictor=predictor, made_at=m, vid=VID, stsd=DAY, stst=STST, stpid=s, predicted_at=p)
            for m, s, p in rows
        ],
    )


def slices(report, dimension):
    return {s.value: s.metrics for s in report.slices if s.dimension == dimension}


def overall(report, predictor="model"):
    return next(s.metrics for s in report.slices if s.dimension == "overall" and s.predictor == predictor)


def excluded(report, predictor="model"):
    counts = next(c for c in report.counts if c.predictor == predictor)
    return {reason: n for reason, n in counts.excluded if n}


def at(minutes=0, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


# Which visit a prediction is scored against


def test_a_stop_passed_twice_is_scored_against_the_next_visit_to_depart(conn):
    label(conn, stpid="A", visit=1, departed=at(5))
    label(conn, stpid="A", visit=2, departed=at(30))
    predict(conn, (at(0), "A", at(6)), (at(10), "A", at(28)))  # +60 s against visit 1, -120 s against visit 2.

    report = score(conn, DAY)

    assert slices(report, "horizon") == {
        "5–10 min": Metrics(n=1, mae_s=60.0, p90_s=60.0, bias_s=60.0),
        "20–30 min": Metrics(n=1, mae_s=120.0, p90_s=120.0, bias_s=-120.0),
    }


def test_two_predictions_made_together_for_a_stop_passed_twice_are_each_scored_against_their_own_visit(conn):
    label(conn, stpid="A", visit=1, departed=at(5))
    label(conn, stpid="A", visit=2, departed=at(20))
    predict(conn, (at(0), "A", at(19, 30)), (at(0), "A", at(5, 10)))  # -30 s against visit 2, +10 s against 1.

    report = score(conn, DAY)

    assert slices(report, "horizon") == {
        "5–10 min": Metrics(n=1, mae_s=10.0, p90_s=10.0, bias_s=10.0),
        "20–30 min": Metrics(n=1, mae_s=30.0, p90_s=30.0, bias_s=-30.0),
    }


def test_of_two_predictions_made_together_the_one_for_a_visit_already_departed_is_left_out(conn):
    label(conn, stpid="A", visit=1, departed=at(0, -5))  # The label has the bus gone; the predictor doesn't yet.
    label(conn, stpid="A", visit=2, departed=at(6))
    predict(conn, (at(0), "A", at(0, 10)), (at(0), "A", at(6, 20)))

    report = score(conn, DAY)

    assert excluded(report) == {ALREADY_DEPARTED: 1}
    assert slices(report, "horizon") == {"5–10 min": Metrics(n=1, mae_s=20.0, p90_s=20.0, bias_s=20.0)}


def test_a_visit_departing_at_the_moment_the_prediction_is_made_is_still_to_come(conn):
    label(conn, departed=at(0))
    predict(conn, (at(0), "B", at(0, 10)))

    assert slices(score(conn, DAY), "horizon") == {"0–2 min": Metrics(n=1, mae_s=10.0, p90_s=10.0, bias_s=10.0)}


# What is left out


def test_each_reason_leaves_out_its_predictions_and_the_rest_are_scored(conn):
    label(conn, stpid="A", visit=1, departed=at(10), gap_s=7201.0)
    label(conn, stpid="A", visit=2, departed=at(40), gap_s=7200.0)
    label(conn, departed=at(20), gap_s=None)
    predict(
        conn,
        (at(0), "Z", at(1)),  # No label at Z on the run.
        (at(50), "B", at(51)),  # Every visit to B departed before it.
        (at(0), "A", at(10)),  # Visit 1's pattern went unconfirmed over 2 h.
        (at(20), "A", at(40)),  # Visit 2's gap is exactly 2 h: kept.
        (at(0), "B", at(20)),  # No gap known: kept.
        (at(-15), "B", at(20)),  # 35 minutes ahead.
    )

    report = score(conn, DAY)

    assert excluded(report) == {NO_LABEL: 1, ALREADY_DEPARTED: 1, PATTERN_GAP: 1, BEYOND_HORIZON: 1}
    assert overall(report).n == 2
    assert [c.predictions for c in report.counts] == [6]
    assert [reason for reason, _ in report.counts[0].excluded] == list(REASONS)


def test_against_arrivals_a_label_with_none_or_one_already_past_is_left_out(conn):
    label(conn, stpid="A", visit=1, departed=at(5), arrived=None)
    label(conn, stpid="A", visit=2, departed=at(25), arrived=at(24))
    label(conn, departed=at(15), arrived=at(14))
    predict(
        conn,
        (at(0), "A", at(5)),  # Visit 1 has no arrival.
        (at(24, 30), "A", at(25)),  # The bus arrived at visit 2 before the prediction and is still there.
        (at(0), "B", at(14, 30)),  # Scored: 30 s late against the arrival.
    )

    report = score(conn, DAY, Target.ARRIVED)

    assert excluded(report) == {NO_ARRIVAL: 1, ALREADY_ARRIVED: 1}
    assert overall(report) == Metrics(n=1, mae_s=30.0, p90_s=30.0, bias_s=30.0)


def test_a_horizon_of_exactly_thirty_minutes_is_left_out(conn):
    label(conn, departed=at(30))
    predict(conn, (at(0), "B", at(30)), (at(0, 1), "B", at(30)))

    report = score(conn, DAY)

    assert excluded(report) == {BEYOND_HORIZON: 1}
    assert slices(report, "horizon") == {"20–30 min": Metrics(n=1, mae_s=0.0, p90_s=0.0, bias_s=0.0)}


# The slices


@pytest.mark.parametrize(
    ("ahead_s", "band"),
    [(0, "0–2 min"), (119, "0–2 min"), (120, "2–5 min"), (299, "2–5 min"), (300, "5–10 min"), (600, "10–20 min"),
     (1200, "20–30 min"), (1799, "20–30 min")],
)  # fmt: skip
def test_a_horizon_on_a_band_edge_falls_in_the_band_it_starts(conn, ahead_s, band):
    label(conn, departed=at(seconds=ahead_s))
    predict(conn, (at(0), "B", at(seconds=ahead_s)))

    assert list(slices(score(conn, DAY), "horizon")) == [band]


@pytest.mark.parametrize(
    ("bracket_s", "band"), [(1, "< 60 s"), (59.9, "< 60 s"), (60, "60–180 s"), (180, "≥ 180 s"), (3600, "≥ 180 s")]
)
def test_a_labels_bracket_on_a_band_edge_falls_in_the_band_it_starts(conn, bracket_s, band):
    label(conn, departed=at(5), bracket_s=bracket_s)
    predict(conn, (at(0), "B", at(5)))

    assert list(slices(score(conn, DAY), "bracket")) == [band]


def test_route_chicago_hour_and_first_stop_come_from_the_label_and_made_at(conn):
    label(conn, stpid="A", visit=1, departed=at(5))
    label(conn, departed=at(-50))
    predict(conn, (at(0), "A", at(5, 10)), (at(-55), "B", at(-50, 20)))  # 08:00 and 07:05 in Chicago.

    report = score(conn, DAY)

    assert list(slices(report, "route")) == ["22"]
    assert slices(report, "hour") == {
        "07": Metrics(n=1, mae_s=20.0, p90_s=20.0, bias_s=20.0),
        "08": Metrics(n=1, mae_s=10.0, p90_s=10.0, bias_s=10.0),
    }
    assert slices(report, "first stop") == {
        "first stop": Metrics(n=1, mae_s=10.0, p90_s=10.0, bias_s=10.0),
        "other stops": Metrics(n=1, mae_s=20.0, p90_s=20.0, bias_s=20.0),
    }


# The metrics


def test_mae_p90_and_bias_over_hand_computed_errors(conn):
    label(conn, stpid="A", visit=1, departed=at(5))
    label(conn, departed=at(10))
    label(conn, stpid="A", visit=2, departed=at(20))
    # Errors +10, -20 and +30 s, made before visit 1 departs; and +100 s against visit 2, made after.
    predict(conn, (at(0), "A", at(5, 10)), (at(0), "B", at(9, 40)), (at(1), "B", at(10, 30)), (at(6), "A", at(21, 40)))

    report = score(conn, DAY)

    # P90 of |errors| 10, 20, 30, 100, interpolated: 30 + 0.7 * (100 - 30) = 79.
    assert overall(report) == Metrics(n=4, mae_s=40.0, p90_s=pytest.approx(79.0), bias_s=30.0)


def test_each_predictor_is_scored_on_its_own(conn):
    label(conn, departed=at(10))
    predict(conn, (at(0), "B", at(10, 30)), predictor="model")
    predict(conn, (at(0), "B", at(9)), (at(5), "B", at(9, 50)), predictor="schedule")

    report = score(conn, DAY)

    assert [c.predictor for c in report.counts] == ["model", "schedule"]
    assert overall(report, "model") == Metrics(n=1, mae_s=30.0, p90_s=30.0, bias_s=30.0)
    assert overall(report, "schedule").n == 2
    assert overall(report, "schedule").bias_s == pytest.approx(-35.0)


# CTA's predictions


def test_ctas_predictions_are_scored_like_any_other(conn):
    predicted_at = at(10, 50)
    prdtm = str(int(predicted_at.replace(tzinfo=UTC).timestamp() * 1000))
    store_cta(conn, prediction_body(prediction(vid=VID, stsd=str(DAY), stst=STST, stpid="B", prdtm=prdtm)), started=T0)
    label(conn, departed=at(10))

    predictions.load_cta(conn, DAY)
    report = score(conn, DAY)

    assert overall(report, "cta") == Metrics(n=1, mae_s=50.0, p90_s=50.0, bias_s=50.0)
