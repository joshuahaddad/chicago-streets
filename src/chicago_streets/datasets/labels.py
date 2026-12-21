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
