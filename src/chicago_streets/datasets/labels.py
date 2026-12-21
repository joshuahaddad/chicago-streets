"""The `arrivals` labels of one service day, and any predictor's predictions joined to them, as polars DataFrames.

A label is one visit of a run (`stsd`, `vid`, `stst`) to stop `stpid` (`labels.arrivals`): the bus departed at
`departed_at`, and arrived at `arrived_at` when its pings show it. `bracket_s` is the seconds between the two
pings its departure was interpolated from, and `pattern_gap_s` the seconds between the pattern fetches around
it, null when unknown (note 0005). Times are naive UTC.

`load` reads a day's labels; `COPY` sends them as CSV for polars to read. `with_labels` joins predictions to
them in polars, the same way whichever predictor made them: CTA's (`datasets.cta_predictions`) or a model's.
"""

import io
from datetime import date

import polars as pl
import psycopg

COPY = """
    COPY (
        SELECT stsd, vid, stst, stpid, departed_at, arrived_at, bracket_s, pattern_gap_s FROM arrivals WHERE stsd = %s
    ) TO STDOUT (FORMAT csv, HEADER)
"""
# A run's stop: what a prediction and its label share.
KEY = ("stsd", "vid", "stst", "stpid")
LABEL = ("departed_at", "arrived_at", "bracket_s", "pattern_gap_s")
ROW = "row"  # Each prediction's place, to put the labels back in the predictions' order.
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


def load(conn: psycopg.Connection, day: date) -> pl.DataFrame:
    """The labels of service day `day`, one row a visit, in no order."""
    csv = io.BytesIO()
    with conn.cursor() as cursor, cursor.copy(COPY, (day,)) as copy:
        for row in copy:
            csv.write(row)
    csv.seek(0)
    return pl.read_csv(csv, schema_overrides=SCHEMA)


def with_labels(predictions: pl.DataFrame, labels: pl.DataFrame) -> pl.DataFrame:
    """Every prediction with its label, then every label no prediction matched: coverage both ways.

    A prediction's label is the visit to its stop on its run (`KEY`) that departs first at or after `made_at`.
    The predictions come first, in their order, one row each; their `LABEL` columns are null when no visit
    matches (none to come, or none at all). Each label that no prediction matched follows, once, with its `KEY`
    and `LABEL` columns and the predictions' other columns null. So a null `departed_at` is a prediction with no
    label, and a null `made_at` a label with no prediction. `visits`, on every row, counts the run's visits to the
    stop: 0 when it has none, 2 for a stop it passes twice.

    `predictions` needs `made_at` and the `KEY` columns, typed as in `SCHEMA`; its other columns pass through
    untouched. `labels` needs the `KEY` and `LABEL` columns, as `load` reads them; a visit is one `departed_at`.
    """
    labels = labels.select(*KEY, *LABEL)
    visits = labels.group_by(KEY).agg(pl.len().alias("visits"))
    # Only the key columns are joined, and the label columns added to `predictions` after: a copy of its other
    # columns would cost about 0.5 GB on a day of CTA's predictions.
    matched = (
        predictions.select(*KEY, "made_at")
        .with_row_index(ROW)
        .sort("made_at")
        .join_asof(
            labels.sort("departed_at"),
            left_on="made_at",
            right_on="departed_at",
            by=KEY,
            strategy="forward",
            check_sortedness=False,
        )
        .join(visits, on=KEY, how="left")
        .with_columns(pl.col("visits").fill_null(0))
        .sort(ROW)
    )
    unmatched = labels.join(matched, on=[*KEY, "departed_at"], how="anti").join(visits, on=KEY, how="left")
    return pl.concat([predictions.hstack(matched.select(*LABEL, "visits")), unmatched], how="diagonal")
