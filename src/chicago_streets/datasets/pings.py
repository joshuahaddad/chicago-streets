"""The pings features are computed from: `positions` on a run, with when each was committed."""

from datetime import datetime, timedelta

import polars as pl

from chicago_streets.contracts import contract

# A ping that landed later than this says where the bus was, not where it is.
MAX_LAG = timedelta(minutes=10)
# The first feet of a pattern, where a bus waits at its terminal. Time there isn't slow driving.
TERMINAL_FT = 500
RUN = ("vid", "stsd", "stst", "pid")
SCHEMA = pl.Schema(
    {
        "vid": pl.String,
        "rt": pl.String,
        "stsd": pl.Date,
        "stst": pl.Int32,
        "pid": pl.Int32,
        "pdist": pl.Int32,
        "tmstmp": pl.Datetime("us"),
        "known_at": pl.Datetime("us"),
    }
)

QUERY = """
    SELECT vid, rt, stsd, stst, pid, pdist, tmstmp, inserted_at AS known_at FROM positions
    WHERE tmstmp >= $1 AND tmstmp <= $3 AND inserted_at >= $2 AND inserted_at <= $3 AND stst IS NOT NULL
"""


@contract(key=("vid", "tmstmp"), columns=SCHEMA)
def pings(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
    """The `positions` table: a row is where bus `vid` was at `tmstmp`, on a run.

    `known_at` is when the ping was committed (`inserted_at`). Gives those known from `start` to `end`, naive UTC, in
    no order.
    """
    parameters = (start - MAX_LAG, start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters}).lazy()
