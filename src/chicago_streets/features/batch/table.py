"""Batch features' tables: adding a service day, and reading them back as features."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

import polars as pl
import psycopg
from psycopg import sql

from chicago_streets.contracts import ContractError, Function, contract, contract_of
from chicago_streets.ingest.gtfs.schedule import stop_time_utc

CHICAGO = "America/Chicago"
# Where `stored` keeps, on a feature, the step that makes its rows.
BUILD = "__build__"
# Chicago time, the morning after the service day.
BUILT_AT = time(7, 30)
# The extra hour is for the night the clocks go back.
REACH = timedelta(days=1, hours=BUILT_AT.hour + 1, minutes=BUILT_AT.minute)


def first_known(stsd: pl.Expr) -> pl.Expr:
    local = stsd.dt.offset_by("1d").dt.combine(BUILT_AT, "us").dt.replace_time_zone(CHICAGO)
    return local.dt.convert_time_zone("UTC").dt.replace_time_zone(None)


def span(stsd: date) -> tuple[datetime, datetime]:
    """The first and last time, naive UTC, that an input of service day `stsd` can become known."""
    return stop_time_utc(stsd, 0), pl.select(first_known(pl.lit(stsd))).item()


def identifiers(names: Iterable[str]) -> sql.Composed:
    return sql.SQL(", ").join(map(sql.Identifier, names))


def stored(table: str, build: Function, *, max_age: timedelta) -> Function:
    """The feature that reads back the rows `build` makes for each service day."""
    day = contract_of(build)
    if day is None:
        raise ContractError(f"{build.__name__} has no contract, so its rows can't be stored")
    key = tuple(name for name in day.key if name != "stsd")
    columns = {name: kind for name, kind in day.columns.items() if name != "stsd"}
    select = sql.SQL("SELECT {} FROM {} WHERE known_at >= $1 AND known_at <= $2")
    query = select.format(identifiers(day.columns), sql.Identifier(table)).as_string()

    # `reach`: far enough to see the newer day that a rebuilt one is behind.
    @contract(key=key, columns=columns, max_age=max_age, reach=max_age)
    def feature(database_url: str, start: datetime, end: datetime) -> pl.LazyFrame:
        parameters = (start, end)
        rows = pl.read_database_uri(query, database_url, engine="adbc", execute_options={"parameters": parameters})
        return newest_day(rows.lazy(), key, max_age)

    feature.__name__ = feature.__qualname__ = table
    feature.__module__, feature.__doc__ = build.__module__, build.__doc__
    setattr(feature, BUILD, build)
    return feature


def build_of(feature: Function) -> Function | None:
    """The step that makes a stored feature's rows, or None when the feature isn't stored."""
    return getattr(feature, BUILD, None)


def newest_day(rows: pl.LazyFrame, key: tuple[str, ...], max_age: timedelta) -> pl.LazyFrame:
    """The builds that were of their key's newest service day when they became known.

    One made over `max_age` after its day was first known is left out: it would make an old value look new.
    """
    in_time = pl.col("known_at") - first_known(pl.col("stsd")) <= max_age
    in_order = rows.filter(in_time).sort("known_at", "stsd")
    return in_order.filter(pl.col("stsd") == pl.col("stsd").cum_max().over(key)).drop("stsd")


def add_day(conn: psycopg.Connection, table: str, stsd: date, rows: pl.DataFrame, *, built_at: datetime) -> int:
    """Add a build of service day `stsd` beside its earlier ones, and return how many rows it has.

    It commits only when no transaction is open on `conn`.
    """
    name = sql.Identifier(table)
    with conn.transaction(), conn.cursor() as cursor:
        # Two builds at once can't both find the day unbuilt.
        cursor.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(name))
        if cursor.execute(sql.SQL("SELECT 1 FROM {} WHERE stsd = %s LIMIT 1").format(name), (stsd,)).fetchone():
            rows = rows.with_columns(known_at=pl.lit(built_at, pl.Datetime("us")))
        with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(name, identifiers(rows.columns))) as copy:
            for row in rows.iter_rows():
                copy.write_row(row)
    return rows.height
