"""Departures as they became known: the `departure_seen` table, rebuilt one service day at a time.

Note 0008's first table of derived facts. `rebuild_day` reads a service day's positions with the time each was
committed, replays every run (`labels.replay.replay`) and replaces that day's rows. A row is what became known at
`known_at` about a run's departure from a stop; one withdrawn then has no values. A departure's label is its
newest row, when that isn't a withdrawal (`datasets.labels`).

`pattern_gap_s` and `pattern_backfilled` are read from the whole fetch history, as note 0005 has them. They are there
to choose which targets to train on, and were not known at `known_at`: a feature must not read them.
"""

import itertools
from dataclasses import dataclass
from datetime import date

import psycopg

from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.labels.arrivals import WINDOW, PatternFetches, read_patterns
from chicago_streets.labels.replay import Committed, Seen, Version, replay

POSITIONS = """
    SELECT vid, stst, tmstmp, inserted_at, pid, pdist, lat, lon FROM positions
    WHERE tmstmp >= %s AND tmstmp < %s AND stsd = %s AND stst IS NOT NULL
    ORDER BY vid, stst
"""
VERSIONS = "SELECT pid, first_seen, last_seen FROM pattern_version ORDER BY pid, first_seen"
DELETE_DAY = "DELETE FROM departure_seen WHERE stsd = %s"
COPY_ROWS = """
    COPY departure_seen (stsd, vid, stst, stpid, visit, known_at, pid, version_first_seen, seq, arrived_at,
                         departed_at, bracket_s, pattern_gap_s, pattern_backfilled) FROM STDIN
"""
# A withdrawn departure's values.
WITHDRAWN = (None,) * 8


def read_versions(conn: psycopg.Connection) -> dict[int, list[Version]]:
    """Every pid's pattern versions, in `first_seen` order."""
    versions: dict[int, list[Version]] = {}
    for pid, first_seen, last_seen in conn.execute(VERSIONS).fetchall():
        versions.setdefault(pid, []).append(Version(first_seen=first_seen, last_seen=last_seen))
    return versions


def values(seen: Seen, fetches: PatternFetches) -> tuple[object, ...]:
    """A row's columns after `known_at`."""
    e = seen.event
    if e is None:
        return WITHDRAWN
    return (
        e.pid,
        e.version,
        e.seq,
        e.arrived_at,
        e.departed_at,
        e.bracket_s,
        fetches.pattern_gap_s(e.pid, e.departed_at),
        fetches.backfilled(e.pid, e.departed_at),
    )


@dataclass(frozen=True, kw_only=True)
class DayResult:
    """What one rebuild wrote: the runs read and the rows stored."""

    runs: int
    rows: int


def rebuild_day(conn: psycopg.Connection, stsd: date) -> DayResult:
    """Replay every run of service day `stsd` and replace that day in `departure_seen`, in one transaction.

    The block commits only when no transaction is open on `conn`, so the connection is autocommit.
    """
    start = stop_time_utc(stsd, 0)
    positions = conn.execute(POSITIONS, (start, start + WINDOW, stsd)).fetchall()
    versions = read_versions(conn)
    patterns = read_patterns(conn)
    fetches = PatternFetches(conn)
    fetches.read_bodies(start, start + WINDOW)
    rows = []
    runs = 0
    for (vid, stst), group in itertools.groupby(positions, key=lambda row: (row[0], row[1])):
        runs += 1
        pings = (
            Committed(known_at=known_at, tmstmp=tmstmp, pid=pid, pdist=pdist, lat=lat, lon=lon)
            for _, _, tmstmp, known_at, pid, pdist, lat, lon in group
        )
        rows += [
            (stsd, vid, stst, seen.stpid, seen.visit, seen.known_at, *values(seen, fetches))
            for seen in replay(pings, versions, patterns)
        ]
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(DELETE_DAY, (stsd,))
        with cursor.copy(COPY_ROWS) as copy:
            for row in rows:
                copy.write_row(row)
    return DayResult(runs=runs, rows=len(rows))
