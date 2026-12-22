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


# The columns `load` reads, typed as Postgres has them.
SCHEMA = pl.Schema(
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
        "INSERT INTO departure_seen VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)",
        (stsd, VID, STST, stpid, visit, departed, PID, VERSION, seq, arrived, departed, bracket_s, gap_s),
    )


def test_load_reads_the_days_labels(conn, database):
    store_label(conn, stpid="A", departed=at(5), arrived=at(4, 30.5), bracket_s=20.0, gap_s=3600.0)
    store_label(conn, stpid="B", departed=at(9))
    store_label(conn, stsd=DAY + timedelta(days=1), stpid="B", departed=at(9) + timedelta(days=1))

    frame = labels.load(database, DAY)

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


def test_load_of_a_day_with_no_labels_is_an_empty_frame_with_the_same_columns(conn, database):
    frame = labels.load(database, DAY)

    assert frame.is_empty()
    assert frame.schema == SCHEMA


# with_labels, on frames built here


def visits(*departures, stsd=DAY):
    """The run's labels, as (stpid, departed_at), each arrived 20 s before it departed."""
    return pl.DataFrame(
        [
            {
                "stsd": stsd,
                "vid": VID,
                "stst": STST,
                "stpid": stpid,
                "departed_at": departed,
                "arrived_at": departed - timedelta(seconds=20),
                "bracket_s": 30.0,
                "pattern_gap_s": None,
            }
            for stpid, departed in departures
        ],
        schema=SCHEMA,
    )


def predictions(*made, **columns):
    """The run's predictions, as (made_at, stpid), with any other `columns`."""
    return pl.DataFrame(
        {
            "made_at": [made_at for made_at, _ in made],
            "stsd": [DAY] * len(made),
            "vid": [VID] * len(made),
            "stst": [STST] * len(made),
            "stpid": [stpid for _, stpid in made],
            **columns,
        },
        schema_overrides={"stst": pl.Int32},
    )


def matches(frame):
    return frame.select("made_at", "stpid", "departed_at", "visits").rows()


def test_a_prediction_gets_the_next_visit_to_depart_its_stop_and_keeps_its_own_columns_first():
    frame = labels.with_labels(
        predictions((at(0), "B"), predicted_at=[at(6)], model=["m1"]), visits(("B", at(5)), ("A", at(1)))
    )

    assert frame.columns == [
        "made_at",
        "stsd",
        "vid",
        "stst",
        "stpid",
        "predicted_at",
        "model",
        "departed_at",
        "arrived_at",
        "bracket_s",
        "pattern_gap_s",
        "visits",
    ]
    assert frame.rows() == [
        (at(0), DAY, VID, STST, "B", at(6), "m1", at(5), at(4, 40), 30.0, None, 1),
        (None, DAY, VID, STST, "A", None, None, at(1), at(0, 40), 30.0, None, 1),  # No prediction for A.
    ]


def test_a_prediction_with_no_visit_or_made_after_its_visit_departed_has_no_label_and_the_visit_shows_alone():
    frame = labels.with_labels(predictions((at(10), "B"), (at(0), "C")), visits(("B", at(5))))

    assert matches(frame) == [(at(10), "B", None, 1), (at(0), "C", None, 0), (None, "B", at(5), 1)]


def test_a_prediction_made_as_its_visit_departs_gets_it():
    frame = labels.with_labels(predictions((at(5), "B")), visits(("B", at(5))))

    assert matches(frame) == [(at(5), "B", at(5), 1)]


def test_a_visit_three_predictions_matched_shows_three_times_in_the_predictions_order():
    frame = labels.with_labels(predictions((at(2), "B"), (at(0), "B"), (at(1), "B"), n=[0, 1, 2]), visits(("B", at(5))))

    assert frame.select("n", "made_at", "departed_at").rows() == [
        (0, at(2), at(5)),
        (1, at(0), at(5)),
        (2, at(1), at(5)),
    ]


def test_predictions_for_a_stop_passed_twice_get_the_visit_to_come_in_their_own_order_and_count_two_visits():
    # CTA predicts both visits at 0, as it does for route 43's stop 8010; both get the first to depart.
    frame = labels.with_labels(
        predictions((at(10), "A"), (at(0), "A"), (at(0), "A")), visits(("A", at(5)), ("A", at(30)))
    )

    assert matches(frame) == [(at(10), "A", at(30), 2), (at(0), "A", at(5), 2), (at(0), "A", at(5), 2)]


def test_the_second_visit_of_a_stop_passed_twice_that_no_prediction_matched_shows_alone():
    frame = labels.with_labels(predictions((at(0), "A")), visits(("A", at(5)), ("A", at(30))))

    assert matches(frame) == [(at(0), "A", at(5), 2), (None, "A", at(30), 2)]


def test_a_label_of_another_service_day_matches_no_prediction():
    frame = labels.with_labels(predictions((at(0), "B")), visits(("B", at(5)), stsd=DAY + timedelta(days=1)))

    assert frame.select("made_at", "stsd", "departed_at", "visits").rows() == [
        (at(0), DAY, None, 0),
        (None, DAY + timedelta(days=1), at(5), 1),
    ]
