"""Batch features' tables: adding a service day, reading them back as features, and simulating past days."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

import polars as pl
import psycopg
from psycopg import sql

from chicago_streets.contracts import TIME, ContractError, Function, contract, contract_of
from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.ingest.utils import utc_now
from chicago_streets.pipeline import Block, block

CHICAGO = "America/Chicago"
# Where `stored` keeps, on a feature, the step that makes its rows.
BUILD = "__build__"
# When a service day is due to be built: Chicago time, the morning after it.
BUILT_AT = time(7, 30)
# The extra hour is for the night the clocks go back.
REACH = timedelta(days=1, hours=BUILT_AT.hour + 1, minutes=BUILT_AT.minute)


def due(stsd: pl.Expr) -> pl.Expr:
    local = stsd.dt.offset_by("1d").dt.combine(BUILT_AT, "us").dt.replace_time_zone(CHICAGO)
    return local.dt.convert_time_zone("UTC").dt.replace_time_zone(None)


def span(stsd: date) -> tuple[datetime, datetime]:
    """The first and last time, naive UTC, that an input of service day `stsd` can become known."""
    return stop_time_utc(stsd, 0), pl.select(due(pl.lit(stsd))).item()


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

    # `reach`: far enough to see the newer day that a late build of an older one is behind.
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

    One that landed over `max_age` after its day was due is left out: it would make an old value look new.
    """
    in_time = pl.col("known_at") - due(pl.col("stsd")) <= max_age
    in_order = rows.filter(in_time).sort("known_at", "stsd")
    return in_order.filter(pl.col("stsd") == pl.col("stsd").cum_max().over(key)).drop("stsd")


def day_rows(build: Function, sources: Block, stsd: date) -> pl.DataFrame:
    """The rows `build` makes for service day `stsd`, from what `sources` knew when the day was due."""
    start, end = span(stsd)
    if utc_now() < end:
        raise ValueError(f"service day {stsd} can't be built before it is due, {end} UTC: its pings may not all be in")
    steps = (sources + block(build, stsd=stsd)).only(build.__name__)
    for step in steps.steps:
        if step.function is not build and (fixed := {"start", "end"} & step.settings.keys()):
            raise ContractError(
                f"{step} has {sorted(fixed)} set, so it can't be read for a service day; leave them unset"
            )
    plan = steps.bind("start", lambda _: start).bind("end", lambda _: end).compile()
    return plan.run([build.__name__])[build.__name__]


def simulate(feature: Function, sources: Block, days: Iterable[date]) -> pl.DataFrame:
    """A stored feature's table, had each of these service days been built on time: known at 07:30 the next morning.

    It assumes that every build was on time, which production's may not have been. It is for `run_asks`' `overrides`,
    so an experiment can ask about moments before the real rows were written, and it stores nothing. `sources` are
    given `start` and `end`, and read a day at a time.
    """
    build, table = build_of(feature), contract_of(feature)
    if build is None or table is None:
        raise ContractError(f"{feature.__name__} isn't a stored feature, so it has no days to simulate")
    built = [
        day_rows(build, sources, stsd).with_columns(known_at=pl.lit(span(stsd)[1], TIME)) for stsd in sorted(set(days))
    ]
    return pl.concat(built).select(table.columns.names())


def add_day(conn: psycopg.Connection, table: str, stsd: date, rows: pl.DataFrame) -> int:
    """Add a build of service day `stsd` beside its earlier ones, and return how many rows it has.

    Its rows are known from when they are written, whatever `known_at` they came with. It commits only when no
    transaction is open on `conn`.
    """
    name = sql.Identifier(table)
    with conn.transaction(), conn.cursor() as cursor:
        # One build at a time, so a later one is stamped later.
        cursor.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(name))
        rows = rows.with_columns(known_at=pl.lit(utc_now(), TIME))
        with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(name, identifiers(rows.columns))) as copy:
            for row in rows.iter_rows():
                copy.write_row(row)
    return rows.height
