"""Patterns define the path the bus takes. They are defined by a pattern id (pid), include stops/seq steps (stpid, seq)
and define pdist for a stop. known_at is when we stored the version (inserted_at), not its first_seen, which can be
backdated to before we had it. The pattern in force is returned including the newest before start."""

from datetime import datetime

import polars as pl

from chicago_streets.contracts import contract

SCHEMA = pl.Schema(
    {
        "pid": pl.Int32,
        "stpid": pl.String,
        "seq": pl.Int32,
        "pdist": pl.Float64,
        "known_at": pl.Datetime("us"),
    }
)

QUERY = """
WITH boundary AS (
    SELECT DISTINCT ON (pid) pid, first_seen, inserted_at FROM pattern_version
    WHERE inserted_at < $1
    ORDER BY pid, inserted_at DESC
), interior AS (
    SELECT pid, first_seen, inserted_at FROM pattern_version
    WHERE inserted_at >= $1 AND inserted_at <= $2
), versions AS (
    SELECT * FROM boundary UNION ALL SELECT * FROM interior
)
SELECT pid, stpid, seq, pdist, inserted_at AS known_at
FROM versions JOIN pattern_point USING (pid, first_seen)
WHERE typ = 'S'
"""


@contract(key=("pid", "stpid", "seq"), columns=SCHEMA)
def patterns(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
    parameters = (start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters}).lazy()
