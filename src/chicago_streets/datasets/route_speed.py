"""The `route_speed` table, a batch feature's: read by when its rows became known, written a service day at a time.

Its Dagster asset (`orchestration.definitions`) writes a day each morning, from `features.route_speed`.
"""

from datetime import date, datetime

import polars as pl
import psycopg

from chicago_streets.contracts import contract

QUERY = "SELECT stsd, rt, route_fps, known_at FROM route_speed WHERE known_at >= $1 AND known_at <= $2"
DELETE_DAY = "DELETE FROM route_speed WHERE stsd = %s"
COPY_ROWS = "COPY route_speed (stsd, rt, route_fps, known_at) FROM STDIN"


@contract(
    key=("stsd", "rt"),
    columns={"stsd": pl.Date, "rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")},
)
def route_speed_table(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
    """The `route_speed` table: a row is route `rt`'s speed on service day `stsd`, in feet a second.

    `known_at` is 07:30 Chicago time the next morning, whenever the day was built. Gives the rows known from `start`
    to `end`, naive UTC, in no order.
    """
    parameters = (start, end)
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters}).lazy()


def replace_route_speed(conn: psycopg.Connection, stsd: date, rows: pl.DataFrame) -> int:
    """Replace service day `stsd` in the table with `rows`, in one transaction. Returns the rows stored.

    The block commits only when no transaction is open on `conn`, so the connection is autocommit.
    """
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(DELETE_DAY, (stsd,))
        with cursor.copy(COPY_ROWS) as copy:
            for row in rows.select("stsd", "rt", "route_fps", "known_at").iter_rows():
                copy.write_row(row)
    return rows.height
