"""Tests for chicago_streets.evaluation.metrics: a predictor's error against a target, on made-up frames."""

from datetime import datetime, timedelta

import polars as pl
import pytest

from chicago_streets.evaluation.metrics import evaluate, horizon

T0 = datetime(2026, 12, 16, 15, 0, 0)  # Naive UTC.


def at(seconds):
    return None if seconds is None else T0 + timedelta(seconds=seconds)


def frame(**columns):
    """A frame of datetime columns given as seconds after T0 (None for null), and any other columns as given."""
    return pl.DataFrame(
        [
            pl.Series(name, [at(s) for s in values], dtype=pl.Datetime)
            if name.endswith("_at")
            else pl.Series(name, values)
            for name, values in columns.items()
        ]
    )


def metrics(row):
    return (row["n"], row["mae_s"], pytest.approx(row["p90_s"]), row["bias_s"])


# Errors -30, 10, 20, 40, 60 s: absolute 10, 20, 30, 40, 60. MAE 160 / 5 = 32. P90 sits at rank
# 0.9 * (5 - 1) = 3.6, so 40 + 0.6 * (60 - 40) = 52. Bias 100 / 5 = 20.
WORKED = frame(
    departed_at=[100, 200, 300, 400, 500],
    predicted_at=[70, 210, 320, 440, 560],
)


def test_the_four_metrics_on_a_case_worked_by_hand():
    out = evaluate(WORKED, target_col="departed_at", pred_col="predicted_at")
    assert out.columns == ["n", "mae_s", "p90_s", "bias_s"]
    assert [metrics(row) for row in out.to_dicts()] == [(5, 32.0, 52.0, 20.0)]


def test_a_late_prediction_is_a_positive_error():
    out = evaluate(frame(departed_at=[100], predicted_at=[160]), target_col="departed_at", pred_col="predicted_at")
    assert out.row(0, named=True)["bias_s"] == 60.0


def test_a_fraction_of_a_second_is_kept():
    df = pl.DataFrame({"departed_at": [T0], "predicted_at": [T0 + timedelta(milliseconds=1500)]})
    out = evaluate(df, target_col="departed_at", pred_col="predicted_at")
    assert out.row(0, named=True)["mae_s"] == 1.5


def test_a_row_with_a_null_target_or_prediction_is_not_scored():
    df = pl.concat([WORKED, frame(departed_at=[None, 100], predicted_at=[100, None])])
    out = evaluate(df, target_col="departed_at", pred_col="predicted_at")
    assert [metrics(row) for row in out.to_dicts()] == [(5, 32.0, 52.0, 20.0)]


def test_by_one_column_gives_a_row_per_value_in_order():
    df = frame(
        route=["9", "66", "9", "66"],
        departed_at=[0, 0, 0, 0],
        predicted_at=[10, -20, 30, 40],
    )
    out = evaluate(df, target_col="departed_at", pred_col="predicted_at", by=["route"])
    assert out.columns == ["route", "n", "mae_s", "p90_s", "bias_s"]
    assert out.select("route", "n", "mae_s", "bias_s").rows() == [("66", 2, 30.0, 10.0), ("9", 2, 20.0, 20.0)]


def test_by_two_columns_gives_a_row_per_pair_in_order():
    df = frame(
        route=["9", "9", "9", "66"],
        hour=[8, 7, 8, 7],
        departed_at=[0, 0, 0, 0],
        predicted_at=[10, 20, 30, 40],
    )
    out = evaluate(df, target_col="departed_at", pred_col="predicted_at", by=["route", "hour"])
    assert out.select("route", "hour", "n", "mae_s").rows() == [
        ("66", 7, 1, 40.0),
        ("9", 7, 1, 20.0),
        ("9", 8, 2, 20.0),
    ]


def test_another_target_and_predictor_are_other_column_names():
    df = frame(
        arrived_at=[0, 100],
        departed_at=[30, 130],
        predicted_at=[10, 120],
        baseline_at=[60, None],
    )
    against_departure = evaluate(df, target_col="departed_at", pred_col="predicted_at")
    against_arrival = evaluate(df, target_col="arrived_at", pred_col="predicted_at")
    baseline = evaluate(df, target_col="departed_at", pred_col="baseline_at")
    assert [metrics(row) for row in against_departure.to_dicts()] == [(2, 15.0, 19.0, -15.0)]
    assert [metrics(row) for row in against_arrival.to_dicts()] == [(2, 15.0, 19.0, 15.0)]
    assert [metrics(row) for row in baseline.to_dicts()] == [(1, 30.0, 30.0, 30.0)]


def test_nothing_to_score_gives_one_row_of_none():
    out = evaluate(frame(departed_at=[None], predicted_at=[100]), target_col="departed_at", pred_col="predicted_at")
    assert out.rows() == [(0, None, None, None)]


@pytest.mark.parametrize(
    ("ahead_s", "band"),
    [
        (-1, None),
        (0, "0-2 min"),
        (119, "0-2 min"),
        (120, "2-5 min"),
        (299, "2-5 min"),
        (300, "5-10 min"),
        (600, "10-20 min"),
        (1200, "20-30 min"),
        (1799, "20-30 min"),
        (1800, None),
        (None, None),
    ],
)
def test_a_horizon_band_holds_its_start_and_not_its_end(ahead_s, band):
    df = frame(made_at=[0], departed_at=[ahead_s])
    assert df.select(horizon("departed_at")).item() == band


def test_the_horizon_is_measured_to_the_column_named():
    df = frame(made_at=[0], arrived_at=[100], departed_at=[130])
    assert df.select(arrived=horizon("arrived_at"), departed=horizon("departed_at")).row(0) == ("0-2 min", "2-5 min")


def test_banded_by_the_predicted_time_a_late_bus_stays_in_the_band_its_prediction_gave():
    # Predicted 25 minutes ahead, departed 35 minutes ahead: scored in 20-30 by the prediction, and in no band
    # by the outcome, which is how the outcome's last band loses its late predictions.
    df = frame(made_at=[0], predicted_at=[1500], departed_at=[2100])
    assert df.select(said=horizon("predicted_at"), happened=horizon("departed_at")).row(0) == ("20-30 min", None)
    banded = df.with_columns(horizon=horizon("predicted_at"))
    out = evaluate(banded, target_col="departed_at", pred_col="predicted_at", by=["horizon"])
    assert out.select("horizon", "n", "bias_s").row(0) == ("20-30 min", 1, -600.0)


def test_the_horizon_can_be_measured_from_another_column():
    df = frame(issued_at=[0], departed_at=[150])
    assert df.select(horizon("departed_at", made_col="issued_at")).item() == "2-5 min"


def test_by_horizon_sorts_bands_in_band_order_and_drops_none():
    # Made so that alphabetical order ("0-2", "10-20", "2-5", ...) and band order differ.
    df = frame(
        made_at=[0, 0, 0, 0, 0, 0],
        departed_at=[700, 1300, 30, 200, 400, 2000],
        predicted_at=[700, 1300, 30, 200, 400, 2000],
    )
    banded = df.with_columns(horizon=horizon("departed_at")).drop_nulls("horizon")
    out = evaluate(banded, target_col="departed_at", pred_col="predicted_at", by=["horizon"])
    assert out["horizon"].to_list() == ["0-2 min", "2-5 min", "5-10 min", "10-20 min", "20-30 min"]
    assert out["n"].to_list() == [1, 1, 1, 1, 1]
