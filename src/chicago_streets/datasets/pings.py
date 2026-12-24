"""The pings features are computed from: `positions` on a run, with when each was committed."""

from datetime import datetime

import polars as pl

from chicago_streets.contracts import contract
from chicago_streets.pings import MAX_LAG

# `tmstmp` is in the primary key and `inserted_at` isn't. A ping is committed after it is made, so the bounds on
# `tmstmp` only drop pings that landed more than `MAX_LAG` late.
QUERY = """
    SELECT vid, rt, stsd, stst, pid, pdist, tmstmp, inserted_at AS known_at FROM positions
    WHERE tmstmp >= $1 AND tmstmp <= $3 AND inserted_at >= $2 AND inserted_at <= $3 AND stst IS NOT NULL
"""


@contract(
    key=("vid", "tmstmp"),
    columns={
        "vid": pl.String,
        "rt": pl.String,
        "stsd": pl.Date,
        "stst": pl.Int32,
        "pid": pl.Int32,
        "pdist": pl.Int32,
        "tmstmp": pl.Datetime("us"),
        "known_at": pl.Datetime("us"),
    },
)
def pings(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
    """The `positions` table: a row is where bus `vid` was at `tmstmp`, on a run.

    `known_at` is when the ping was committed (`inserted_at`). Gives those known from `start` to `end`, naive UTC, in
    no order.
    """
    parameters = (start - MAX_LAG, start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters}).lazy()
