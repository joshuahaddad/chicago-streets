"""The pings features are computed from: `positions` on a run, with `known_at`, when each was committed."""

from datetime import datetime, timedelta

import polars as pl

# `tmstmp` is in the primary key and `inserted_at` isn't. A ping is committed after it is made, so the bounds on
# `tmstmp` only drop pings that landed more than `MAX_LAG` late, which no feature uses.
QUERY = """
    SELECT vid, rt, stsd, stst, pid, pdist, tmstmp, inserted_at AS known_at FROM positions
    WHERE tmstmp >= $1 AND tmstmp <= $3 AND inserted_at >= $2 AND inserted_at <= $3 AND stst IS NOT NULL
"""
# The first feet of a pattern, where a bus waits at its terminal. Time there isn't slow driving.
TERMINAL_FT = 500
# A ping that landed later than this says where the bus was, not where it is.
MAX_LAG = timedelta(minutes=10)


def load(database_url: str, start: datetime, end: datetime) -> pl.DataFrame:
    """The pings committed from `start` to `end`, both naive UTC, in no order."""
    parameters = (start - MAX_LAG, start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters})
