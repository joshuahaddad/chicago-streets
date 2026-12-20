"""A point-in-time training set for a range of service days: the (run, t) rows expanded to the stops ahead.

The rules are design note 0007's. Only the (run, t) grain is stored (`chicago_streets.features.day`); this joins
each row with its run's departures in `arrivals` from the stops ahead of its newest kept ping, on the same pattern
version, departing within `HORIZON` of t. `arrivals` gives the target only (`departed_at` − t), never a feature;
the per-stop features come from the row and the pattern: distance and stops left, and the bus ahead's time since
it left that stop and over the stretch to it. `main` writes one range to a Parquet file.
"""

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from datetime import date, timedelta

import duckdb
import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import fs

from chicago_streets.errors import ConfigurationError
from chicago_streets.features.day import day_path, open_store
from chicago_streets.ingest.utils import DATABASE_URL_VARIABLE, configure_logging

logger = logging.getLogger(__name__)

# How far ahead a target departure may be (note 0007).
HORIZON = timedelta(minutes=30)

ARRIVALS = """
    SELECT stsd, vid, stst, stpid, visit, pid, version_first_seen, seq, departed_at, pattern_gap_s, pattern_backfilled
    FROM arrivals WHERE stsd = ANY(%s)
"""
ARRIVALS_SCHEMA = pa.schema(
    [
        ("stsd", pa.date32()),
        ("vid", pa.string()),
        ("stst", pa.int32()),
        ("stpid", pa.string()),
        ("visit", pa.int16()),
        ("pid", pa.int32()),
        ("version_first_seen", pa.timestamp("us")),
        ("seq", pa.int32()),
        ("departed_at", pa.timestamp("us")),
        ("pattern_gap_s", pa.float64()),
        ("pattern_backfilled", pa.bool_()),
    ]
)
STOPS = "SELECT pid, first_seen, seq, pdist FROM pattern_point WHERE typ = 'S'"
STOPS_SCHEMA = pa.schema(
    [("pid", pa.int32()), ("first_seen", pa.timestamp("us")), ("seq", pa.int32()), ("pdist", pa.float64())]
)

# `n` is the row's next stop, `s` the target stop; a stop's place on its pattern counts the stops left.
EXPAND = """
    WITH placed AS (
        SELECT *, row_number() OVER (PARTITION BY pid, first_seen ORDER BY seq) AS place FROM stops
    )
    SELECT
        g.* EXCLUDE (ahead_departures),
        a.stpid, a.visit, a.seq,
        s.pdist - g.pdist AS distance_left_ft,
        s.place - n.place + 1 AS stops_left,
        list_filter(g.ahead_departures, lambda d: d.seq = a.seq)[1].since_s AS ahead_since_stop_s,
        g.ahead_since_next_stop_s - ahead_since_stop_s AS ahead_stretch_s,
        a.pattern_gap_s, a.pattern_backfilled,
        epoch(a.departed_at) - epoch(g.t) AS target_s
    FROM grain g
    JOIN arrivals a
      ON a.stsd = g.stsd AND a.vid = g.vid AND a.stst = g.stst
     AND a.pid = g.pid AND a.version_first_seen = g.version_first_seen
    JOIN placed s ON s.pid = a.pid AND s.first_seen = a.version_first_seen AND s.seq = a.seq
    JOIN placed n ON n.pid = g.pid AND n.first_seen = g.version_first_seen AND n.seq = g.next_seq
    WHERE s.pdist > g.pdist AND a.departed_at <= g.t + to_seconds($horizon)
    ORDER BY g.stsd, g.vid, g.stst, g.t, s.place
"""


def read_arrivals(conn: psycopg.Connection, days: Sequence[date]) -> pa.Table:
    """The departures of the days given: the targets."""
    rows = conn.execute(ARRIVALS, (list(days),)).fetchall()
    return pa.Table.from_pylist([dict(zip(ARRIVALS_SCHEMA.names, row, strict=True)) for row in rows], ARRIVALS_SCHEMA)


def read_stops(conn: psycopg.Connection) -> pa.Table:
    """Every stored pattern version's stops."""
    rows = conn.execute(STOPS).fetchall()
    return pa.Table.from_pylist([dict(zip(STOPS_SCHEMA.names, row, strict=True)) for row in rows], STOPS_SCHEMA)


def expand(grain: pa.Table, arrivals: pa.Table, stops: pa.Table) -> pa.Table:
    """One row per (run, t, stop ahead) whose departure is within `HORIZON` of t, with its target in seconds."""
    with duckdb.connect() as db:
        db.register("grain", grain)
        db.register("arrivals", arrivals)
        db.register("stops", stops)
        return db.sql(EXPAND, params={"horizon": HORIZON.total_seconds()}).to_arrow_table()


def service_days(first: date, last: date) -> list[date]:
    """Every service day from `first` to `last`, both included."""
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def training_set(conn: psycopg.Connection, filesystem: fs.FileSystem, base: str, first: date, last: date) -> pa.Table:
    """The training rows of service days `first` to `last`, from their stored (run, t) files and `arrivals`."""
    days = service_days(first, last)
    grain = pa.concat_tables(pq.read_table(day_path(base, day), filesystem=filesystem) for day in days)
    return expand(grain, read_arrivals(conn, days), read_stops(conn))


def main(argv: Sequence[str] | None = None) -> int:
    """Write the training set for a range of service days to a local Parquet file, and return the exit status."""
    configure_logging()
    parser = argparse.ArgumentParser(description="Expand stored (run, t) features into a training set.")
    parser.add_argument("--features", required=True, help="where features.day wrote: s3://bucket/prefix or a path")
    parser.add_argument("--out", required=True, help="the Parquet file to write")
    parser.add_argument("first", type=date.fromisoformat, help="first service day, YYYY-MM-DD")
    parser.add_argument("last", type=date.fromisoformat, help="last service day, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        if DATABASE_URL_VARIABLE not in os.environ:
            raise ConfigurationError(f"{DATABASE_URL_VARIABLE}: not set")
        filesystem, base = open_store(args.features, os.environ)
        with psycopg.connect(os.environ[DATABASE_URL_VARIABLE]) as conn:
            table = training_set(conn, filesystem, base, args.first, args.last)
        pq.write_table(table, args.out, compression="zstd")
        logger.info("training set %s to %s: %d rows at %s", args.first, args.last, table.num_rows, args.out)
    except ConfigurationError as error:
        logger.error("training set: configuration: %s", error)
        return 1
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.error("training set: Postgres failed: %s", type(error).__name__)
        return 1
    except OSError as error:
        logger.error("training set: storage failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
