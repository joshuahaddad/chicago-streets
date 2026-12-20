"""The (run, t) rows of one service day, on a 2-minute clock grid, written as one Parquet file.

The rules are design note 0007's. `load_day` reads, for service day `stsd`, every input the features could need:
the positions of every run in the day's window with their `inserted_at` (runs of the days either side can be the
bus ahead), the pattern versions, the GTFS feeds covering the day and each run's trip in each of them.
`build_rows` walks the grid and calls `chicago_streets.features.bus` at each t on what was known at t, so it reads
no table and serving can make the same calls. `write_day` stores the rows; `main` does all three for the days given.
"""

import argparse
import bisect
import itertools
import logging
import os
import sys
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta
from typing import Any

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import fs

from chicago_streets.errors import ConfigurationError
from chicago_streets.features.bus import (
    MAX_PING_AGE,
    GrainRow,
    KnownPing,
    RunState,
    StopVisit,
    TripSchedule,
    bus_ahead,
    bus_features,
    run_state,
)
from chicago_streets.ingest.gtfs.schedule import (
    Feed,
    feeds_covering,
    in_force,
    pick_trip,
    stop_departures,
    stop_time_utc,
    trip_starts,
)
from chicago_streets.ingest.utils import DATABASE_URL_VARIABLE, configure_logging
from chicago_streets.labels.arrivals import WINDOW, PatternKey, Ping, Stop, read_patterns

logger = logging.getLogger(__name__)

# The grid's spacing: t falls on multiples of it since the epoch (note 0007).
GRID = timedelta(minutes=2)
EPOCH = datetime(1970, 1, 1)
# Grid points written to the file at a time: an hour, about 40,000 rows at the busiest.
BATCH_POINTS = 30
# The variables `main` reads to reach object storage (note 0007): AWS's own, so no client needs store-specific code.
ENDPOINT_VARIABLE = "AWS_ENDPOINT_URL"
REGION_VARIABLE = "AWS_DEFAULT_REGION"
# The bucket compose names, and where in it the (run, t) files go when `--out` isn't given.
BUCKET_VARIABLE = "FEATURES_BUCKET"
PREFIX = "features/run_t"

POSITIONS = """
    SELECT vid, stsd, stst, rt, tmstmp, inserted_at, pid, pdist, lat, lon FROM positions
    WHERE tmstmp >= %s AND tmstmp < %s AND stsd IS NOT NULL AND stst IS NOT NULL
    ORDER BY vid, stsd, stst, tmstmp
"""
VERSIONS = "SELECT pid, first_seen FROM pattern_version ORDER BY pid, first_seen"

type RunKey = tuple[str, date, int]  # (vid, stsd, stst)
type ScheduleKey = tuple[str, str, int, int]  # (feed_id, rt, stst, pid)


@dataclass(frozen=True, kw_only=True)
class Run:
    """One run's route and its pings, in `tmstmp` order, each on the pattern version in force at its `tmstmp`."""

    rt: str
    pings: tuple[KnownPing, ...]


@dataclass(frozen=True, kw_only=True)
class DayInputs:
    """Everything the features of service day `stsd` read, each with when it became known.

    `runs` includes the runs of other service days in the window, as buses ahead; rows are made for `stsd`'s only.
    `schedules` has, for each feed covering the day, the trip each of the day's runs matches in it (or None).
    """

    stsd: date
    runs: Mapping[RunKey, Run]
    patterns: Mapping[PatternKey, Sequence[Stop]]
    feeds: Sequence[Feed]
    schedules: Mapping[ScheduleKey, TripSchedule | None]

    def known_by(self, t: datetime) -> "DayInputs":
        """These inputs cut to what was known at t: for tests that features at t don't change without the rest."""
        runs = {
            key: replace(run, pings=tuple(p for p in run.pings if p.inserted_at <= t)) for key, run in self.runs.items()
        }
        feeds = [f for f in self.feeds if f.fetched_at <= t]
        ids = {f.feed_id for f in feeds}
        return replace(
            self,
            runs={key: run for key, run in runs.items() if run.pings},
            patterns={key: stops for key, stops in self.patterns.items() if key[1] <= t},
            feeds=feeds,
            schedules={key: s for key, s in self.schedules.items() if key[0] in ids},
        )


def version_at(versions: Mapping[int, list[datetime]], pid: int, at: datetime) -> datetime | None:
    """The `first_seen` of the pid's newest version first seen at or before `at`: the version in force then."""
    firsts = versions.get(pid, [])
    i = bisect.bisect_right(firsts, at)
    return firsts[i - 1] if i else None


def read_runs(conn: psycopg.Connection, stsd: date, versions: Mapping[int, list[datetime]]) -> dict[RunKey, Run]:
    """Every run with positions in the day's window, with pings on no stored pattern version left out."""
    start = stop_time_utc(stsd, 0)
    runs: dict[RunKey, Run] = {}
    rows = conn.execute(POSITIONS, (start, start + WINDOW)).fetchall()
    for (vid, day, stst), group in itertools.groupby(rows, key=lambda row: (row[0], row[1], row[2])):
        group = list(group)
        pings = []
        for _, _, _, _, tmstmp, inserted_at, pid, pdist, lat, lon in group:
            version = version_at(versions, pid, tmstmp)
            if version is not None:
                ping = Ping(tmstmp=tmstmp, pid=pid, version=version, pdist=pdist, lat=lat, lon=lon)
                pings.append(KnownPing(ping=ping, inserted_at=inserted_at))
        if pings:
            runs[(vid, day, stst)] = Run(rt=group[0][3], pings=tuple(pings))
    return runs


def scheduled_departures(stsd: date, stops: Sequence[tuple[str, int | None]]) -> dict[StopVisit, datetime]:
    """A trip's departures by (stop, visit), as naive UTC: a stop the trip passes twice counts two visits."""
    visits: dict[str, int] = {}
    departures = {}
    for stop_id, seconds in stops:
        visits[stop_id] = visits.get(stop_id, 0) + 1
        if seconds is not None:
            departures[(stop_id, visits[stop_id])] = stop_time_utc(stsd, seconds)
    return departures


def read_schedules(
    conn: psycopg.Connection, stsd: date, feeds: Sequence[Feed], runs: Mapping[RunKey, Run]
) -> dict[ScheduleKey, TripSchedule | None]:
    """The trip of each of the day's runs, for each pid it runs on, in each feed: as `match_trip` picks it."""
    wanted = {(run.rt, stst, p.ping.pid) for (_, day, stst), run in runs.items() if day == stsd for p in run.pings}
    schedules: dict[ScheduleKey, TripSchedule | None] = {}
    for feed in feeds:
        starts = trip_starts(conn, feed_id=feed.feed_id, service_date=stsd)
        trips = {key: pick_trip(starts.get((key[0], key[1]), []), pid=key[2]) for key in wanted}
        stops = stop_departures(conn, feed_id=feed.feed_id, trip_ids=sorted({t for t in trips.values() if t}))
        for (rt, stst, pid), trip_id in trips.items():
            schedules[(feed.feed_id, rt, stst, pid)] = (
                None
                if trip_id is None
                else TripSchedule(
                    feed_id=feed.feed_id,
                    fetched_at=feed.fetched_at,
                    departures=scheduled_departures(stsd, stops.get(trip_id, [])),
                )
            )
    return schedules


def load_day(conn: psycopg.Connection, stsd: date) -> DayInputs:
    """Read every input service day `stsd`'s features could need."""
    versions: dict[int, list[datetime]] = {}
    for pid, first_seen in conn.execute(VERSIONS):
        versions.setdefault(pid, []).append(first_seen)
    runs = read_runs(conn, stsd, versions)
    feeds = feeds_covering(conn, stsd)
    return DayInputs(
        stsd=stsd,
        runs=runs,
        patterns=read_patterns(conn),
        feeds=feeds,
        schedules=read_schedules(conn, stsd, feeds, runs),
    )


def grid_after(at: datetime) -> datetime:
    """The first grid point at or after `at`."""
    steps = -((EPOCH - at) // GRID)  # Ceiling division.
    return EPOCH + steps * GRID


def span(run: Run) -> tuple[datetime, datetime]:
    """When a run can have state: from its first ping known to `MAX_PING_AGE` after its newest one."""
    return min(p.inserted_at for p in run.pings), max(p.ping.tmstmp for p in run.pings) + MAX_PING_AGE


def build_rows(inputs: DayInputs, *, only_at: Sequence[datetime] | None = None) -> list[GrainRow]:
    """The day's (run, t) rows, for every grid point (or only those in `only_at`), in t order."""
    return [row for rows in rows_by_grid_point(inputs, only_at=only_at) for row in rows]


def rows_by_grid_point(inputs: DayInputs, *, only_at: Sequence[datetime] | None = None) -> Iterator[list[GrainRow]]:
    """`build_rows`, one grid point's rows at a time, so a day need not be held whole."""
    spans = {key: span(run) for key, run in inputs.runs.items()}
    own = [key for key in inputs.runs if key[1] == inputs.stsd]
    if not own:
        return
    first = grid_after(min(spans[k][0] for k in own))
    last = max(spans[k][1] for k in own)
    points = only_at if only_at is not None else [first + n * GRID for n in range(int((last - first) / GRID) + 1)]
    for t in points:
        rows: list[GrainRow] = []
        states: dict[RunKey, RunState] = {}
        for key, (start, end) in spans.items():
            if start <= t <= end:
                state = run_state(key[0], inputs.runs[key].pings, inputs.patterns, t)
                if state is not None:
                    states[key] = state
        by_version: dict[PatternKey, list[RunState]] = {}
        for state in states.values():
            by_version.setdefault(state.latest.key, []).append(state)
        feed = in_force(list(inputs.feeds), t)
        for key, state in states.items():
            _, stsd, stst = key
            if stsd != inputs.stsd:
                continue
            rt = inputs.runs[key].rt
            schedule = None if feed is None else inputs.schedules.get((feed.feed_id, rt, stst, state.latest.pid))
            rows.append(
                bus_features(
                    stsd=stsd,
                    stst=stst,
                    rt=rt,
                    t=t,
                    own=state,
                    ahead=bus_ahead(state, (s for s in by_version[state.latest.key] if s is not state)),
                    stops=inputs.patterns[state.latest.key],
                    schedule=schedule,
                )
            )
        yield rows


AHEAD_DEPARTURE = pa.struct([("seq", pa.int32()), ("since_s", pa.float64())])
SCHEMA = pa.schema(
    [
        ("stsd", pa.date32()),
        ("vid", pa.string()),
        ("stst", pa.int32()),
        ("t", pa.timestamp("us")),
        ("rt", pa.string()),
        ("pid", pa.int32()),
        ("version_first_seen", pa.timestamp("us")),
        ("pdist", pa.float64()),
        ("ping_age_s", pa.float64()),
        ("speed_fps", pa.float64()),
        ("next_seq", pa.int32()),
        ("last_departed_seq", pa.int32()),
        ("since_last_departure_s", pa.float64()),
        ("schedule_deviation_s", pa.float64()),
        ("feed_id", pa.string()),
        ("ahead_vid", pa.string()),
        ("ahead_gap_ft", pa.float64()),
        ("ahead_ping_age_s", pa.float64()),
        ("ahead_since_next_stop_s", pa.float64()),
        ("ahead_departures", pa.list_(AHEAD_DEPARTURE)),
        ("minute_of_day", pa.int16()),
        ("day_of_week", pa.int8()),
        ("inputs_known_at", pa.timestamp("us")),
    ]
)


def to_table(rows: Sequence[GrainRow]) -> pa.Table:
    """The rows as an Arrow table with `SCHEMA`, one column per `GrainRow` field."""
    columns: dict[str, list[Any]] = {f.name: [] for f in fields(GrainRow)}
    for row in rows:
        for name, values in columns.items():
            values.append(getattr(row, name))
    columns["ahead_departures"] = [
        [{"seq": d.seq, "since_s": d.since_s} for d in ds] for ds in columns["ahead_departures"]
    ]
    return pa.table(columns, schema=SCHEMA)


def day_path(base: str, stsd: date) -> str:
    """Where a service day's file goes under `base`: one file a day, named by the day."""
    return f"{base.rstrip('/')}/stsd={stsd.isoformat()}.parquet"


def write_day(tables: Iterable[pa.Table], filesystem: fs.FileSystem, base: str, stsd: date) -> tuple[str, int]:
    """Write one service day's tables as one file, replacing any earlier one; return its path and its rows."""
    path = day_path(base, stsd)
    filesystem.create_dir(base, recursive=True)
    rows = 0
    with pq.ParquetWriter(path, SCHEMA, filesystem=filesystem, compression="zstd") as writer:
        for table in tables:
            writer.write_table(table)
            rows += table.num_rows
    return path, rows


def batches(inputs: DayInputs) -> Iterator[pa.Table]:
    """The day's rows as tables of `BATCH_POINTS` grid points each."""
    points = rows_by_grid_point(inputs)
    while batch := [row for rows in itertools.islice(points, BATCH_POINTS) for row in rows]:
        yield to_table(batch)


def open_store(uri: str, environ: Mapping[str, str]) -> tuple[fs.FileSystem, str]:
    """The filesystem and base path for `uri`: `s3://bucket/prefix` through AWS's own variables, else a local path."""
    if not uri.startswith("s3://"):
        return fs.LocalFileSystem(), uri
    for name in (ENDPOINT_VARIABLE, REGION_VARIABLE):
        if name not in environ:
            raise ConfigurationError(f"{name}: not set")
    store = fs.S3FileSystem(
        endpoint_override=environ[ENDPOINT_VARIABLE],
        region=environ[REGION_VARIABLE],
        force_virtual_addressing=False,  # Path-style addressing (note 0007).
    )
    return store, uri.removeprefix("s3://")


def main(argv: Sequence[str] | None = None) -> int:
    """Build and write the (run, t) rows of each service day given, and return the exit status."""
    configure_logging()
    parser = argparse.ArgumentParser(description="Build point-in-time features for service days (stsd).")
    parser.add_argument(
        "--out", help=f"s3://bucket/prefix, or a local directory; s3://${BUCKET_VARIABLE}/{PREFIX} if not given"
    )
    parser.add_argument("days", nargs="+", type=date.fromisoformat, help="service days, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        if DATABASE_URL_VARIABLE not in os.environ:
            raise ConfigurationError(f"{DATABASE_URL_VARIABLE}: not set")
        if args.out is None and BUCKET_VARIABLE not in os.environ:
            raise ConfigurationError(f"{BUCKET_VARIABLE}: not set, and no --out")
        out = args.out or f"s3://{os.environ[BUCKET_VARIABLE]}/{PREFIX}"
        filesystem, base = open_store(out, os.environ)
        with psycopg.connect(os.environ[DATABASE_URL_VARIABLE], autocommit=True) as conn:
            for day in args.days:
                started = time.monotonic()
                inputs = load_day(conn, day)
                loaded = time.monotonic()
                path, rows = write_day(batches(inputs), filesystem, base, day)
                logger.info(
                    "features %s: %d rows, load %.1f s, build %.1f s, at %s",
                    day,
                    rows,
                    loaded - started,
                    time.monotonic() - loaded,
                    path,
                )
    except ConfigurationError as error:
        logger.error("features: configuration: %s", error)
        return 1
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.error("features: Postgres failed: %s", type(error).__name__)
        return 1
    except OSError as error:
        logger.error("features: storage failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
