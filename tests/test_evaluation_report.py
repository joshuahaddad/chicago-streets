"""Tests for chicago_streets.evaluation.report: the command that prints a day's report."""

from datetime import date

from chicago_streets.evaluation.metrics import REASONS, Counts, Metrics, Report, Slice, Target
from chicago_streets.evaluation.report import main, render
from chicago_streets.ingest.utils import DATABASE_URL_VARIABLE

DAY = date(2026, 11, 20)


def test_the_command_prints_the_report_for_the_day(database, monkeypatch, capsys):
    monkeypatch.setenv(DATABASE_URL_VARIABLE, database)

    assert main([str(DAY), "--target", "arrived"]) == 0

    out = capsys.readouterr().out
    assert out.startswith(f"# Arrival predictions, service day {DAY}, against `arrived_at`")


def test_the_command_names_a_missing_setting_and_exits_one(monkeypatch, caplog):
    monkeypatch.delenv(DATABASE_URL_VARIABLE, raising=False)

    assert main([str(DAY)]) == 1
    assert f"{DATABASE_URL_VARIABLE}: not set" in caplog.text


def test_the_report_has_a_table_of_counts_and_one_for_each_dimension_with_slices():
    metrics = Metrics(n=3, mae_s=40.0, p90_s=79.0, bias_s=-30.0)
    report = Report(
        day=DAY,
        target=Target.DEPARTED,
        counts=(Counts(predictor="cta", predictions=5, scored=3, excluded=tuple((r, 1) for r in REASONS[:2])),),
        slices=(
            Slice(predictor="cta", dimension="overall", value="all", metrics=metrics),
            Slice(predictor="cta", dimension="hour", value="07", metrics=metrics),
        ),
    )

    text = render(report)

    assert "| cta | 5 | 3 | 1 | 1 |" in text
    assert (
        "## Overall\n\n| predictor | n | MAE s | P90 s | bias s |\n|---|--:|--:|--:|--:|\n"
        "| cta | 3 | 40.0 | 79.0 | -30.0 |" in text
    )
    assert "## Hour in Chicago\n\n| predictor | hour in Chicago | n |" in text
    assert "| cta | 07 | 3 | 40.0 | 79.0 | -30.0 |" in text
    assert "## Route" not in text
