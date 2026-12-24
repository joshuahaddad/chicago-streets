"""The `route_speed` table, a batch feature's: read by when its rows became known, added to a service day at a time.

Its Dagster asset (`orchestration.definitions`) adds a day each morning, from `features.route_speed`. Rows are only
added (note 0008): a day built again gets new rows beside its first ones.
"""

from datetime import date, datetime

import polars as pl
import psycopg

from chicago_streets.contracts import contract

QUERY = "SELECT stsd, rt, route_fps, known_at FROM route_speed WHERE known_at >= $1 AND known_at <= $2"
# One build at a time: two at once can't both find the day unbuilt. Reads go on.
LOCK = "LOCK TABLE route_speed IN SHARE ROW EXCLUSIVE MODE"
DAY_IS_BUILT = "SELECT 1 FROM route_speed WHERE stsd = %s LIMIT 1"
COPY_ROWS = "COPY route_speed (stsd, rt, route_fps, known_at) FROM STDIN"


@contract(
    key=("stsd", "rt"),
    columns={"stsd": pl.Date, "rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")},
)
def route_speed_table(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
    """The `route_speed` table: a row is route `rt`'s speed on service day `stsd`, in feet a second, from one build.

    `known_at` is 07:30 Chicago time the next morning for the day's first build, whenever it ran, and the time of the
    build for a later one. Gives the rows known from `start` to `end`, naive UTC, in no order.
    """
    parameters = (start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters}).lazy()


def add_route_speed(conn: psycopg.Connection, stsd: date, rows: pl.DataFrame, *, built_at: datetime) -> int:
    """Add a build of service day `stsd` to the table, in one transaction. Returns the rows stored.

    The day's first build keeps the `known_at` of `rows`. A later one is known from `built_at`, naive UTC, and the
    earlier rows stay as they were. The block commits only when no transaction is open on `conn`, so the connection
    is autocommit.
    """
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(LOCK)
        if cursor.execute(DAY_IS_BUILT, (stsd,)).fetchone():
            rows = rows.with_columns(known_at=pl.lit(built_at, pl.Datetime("us")))
        with cursor.copy(COPY_ROWS) as copy:
            for row in rows.select("stsd", "rt", "route_fps", "known_at").iter_rows():
                copy.write_row(row)
    return rows.height
