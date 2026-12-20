"""The evaluation report as markdown, and the command that prints it for one service day.

`python -m chicago_streets.evaluation 2026-12-19 [--target departed|arrived]` scores CTA's own predictions
for that day and prints the report to stdout. It reads Postgres from `DATABASE_URL` and writes only to
temporary tables.
"""

import argparse
import logging
import os
import time
from collections.abc import Sequence
from datetime import date

import psycopg

from chicago_streets.errors import ConfigurationError
from chicago_streets.evaluation import predictions
from chicago_streets.evaluation.metrics import (
    DIMENSIONS,
    HORIZON,
    MAX_PATTERN_GAP,
    OVERALL,
    REASONS,
    Report,
    Target,
    score,
)
from chicago_streets.ingest.utils import DATABASE_URL_VARIABLE, configure_logging

logger = logging.getLogger(__name__)

HEADINGS = {"hour": "hour in Chicago", "bracket": "label bracket"}
METRICS = "| n | MAE s | P90 s | bias s |"
ALIGN = "--:|--:|--:|--:|"


def render(report: Report) -> str:
    """The report as markdown: what was scored and left out, then a table for each dimension."""
    lines = [
        f"# Arrival predictions, service day {report.day}, against `{report.target.value}_at`",
        "",
        f"Horizon under {HORIZON.total_seconds() / 60:.0f} min; labels whose pattern went unconfirmed over "
        f"{MAX_PATTERN_GAP.total_seconds() / 3600:.0f} h left out. Error is predicted less actual: positive is late.",
        "",
        "## Predictions",
        "",
    ]
    if report.counts:
        lines += [
            "| predictor | predictions | scored | " + " | ".join(REASONS) + " |",
            "|---|--:|--:|" + "--:|" * len(REASONS),
        ]
        for c in report.counts:
            cells = [c.predictor, f"{c.predictions:,}", f"{c.scored:,}", *(f"{n:,}" for _, n in c.excluded)]
            lines.append("| " + " | ".join(cells) + " |")
    else:
        lines.append("No predictions.")
    for dimension in DIMENSIONS:
        rows = [s for s in report.slices if s.dimension == dimension]
        if not rows:
            continue
        name = HEADINGS.get(dimension, dimension)
        keys = "| predictor " if dimension == OVERALL else f"| predictor | {name} "
        lines += ["", f"## {name[0].upper()}{name[1:]}", "", keys + METRICS, "|---" * keys.count("|") + "|" + ALIGN]
        for s in rows:
            m = s.metrics
            value = f"| {s.predictor} " if dimension == OVERALL else f"| {s.predictor} | {s.value} "
            lines.append(f"{value}| {m.n:,} | {m.mae_s:.1f} | {m.p90_s:.1f} | {m.bias_s:+.1f} |")
    return "\n".join(lines) + "\n"


def evaluate_cta(conn: psycopg.Connection, day: date, target: Target) -> Report:
    """Load CTA's predictions for `day` and score them against `target`."""
    started = time.monotonic()
    predictions.create(conn)
    loaded = predictions.load_cta(conn, day)
    logger.info("evaluation %s: %d CTA predictions loaded, %.1f s", day, loaded, time.monotonic() - started)
    started = time.monotonic()
    report = score(conn, day, target)
    logger.info("evaluation %s: scored against %s, %.1f s", day, target.value, time.monotonic() - started)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """Print the report for the service day given, and return the exit status."""
    configure_logging()
    parser = argparse.ArgumentParser(description="Score CTA's arrival predictions for a service day (stsd).")
    parser.add_argument("day", type=date.fromisoformat, help="service day, YYYY-MM-DD")
    parser.add_argument("--target", type=Target, choices=list(Target), default=Target.DEPARTED)
    args = parser.parse_args(argv)
    try:
        if DATABASE_URL_VARIABLE not in os.environ:
            raise ConfigurationError(f"{DATABASE_URL_VARIABLE}: not set")
        with psycopg.connect(os.environ[DATABASE_URL_VARIABLE], autocommit=True) as conn:
            report = evaluate_cta(conn, args.day, args.target)
    except ConfigurationError as error:
        logger.error("evaluation: configuration: %s", error)
        return 1
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.error("evaluation: Postgres failed: %s", type(error).__name__)
        return 1
    print(render(report), end="")
    return 0
