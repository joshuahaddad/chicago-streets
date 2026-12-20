"""Patterns into Postgres, versioned: a version is a run of identical content, timed by when it was seen.

The rules are in docs/design/0006-pattern-versions.md. `store_pattern` compares one fetched pattern with the
latest stored version of its `pid`, by `content_hash`:

- No version yet: the first version, backdated to the pid's first position when one is given.
- The same hash: only that version's `last_seen` moves, never backwards.
- A different hash, an older version's included: a new version from the fetch time. A, B, A is three versions.
- A different hash fetched no later than the latest version's `last_seen` (a writer that fell behind another):
  nothing is stored, since nothing says where in the stored run it belongs.

The fetch time is the request's `request_start_time`, taken before the request was sent.

`store_pattern` takes a transaction-scoped advisory lock on the pid before it reads, so two writers storing
the same pid take turns: the second reads what the first committed. The watcher is the only writer (note
0006), so the lock is a guard, and the table's exclusion constraint backs it: a pid's versions can't overlap.

`write_request` writes one `getpatterns` request as one transaction, as the positions writer does (note
0004): its `request_log` row, its raw body, and every pattern its body parsed into. A replayed request adds
no row and moves nothing.
"""

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from chicago_streets.ingest.bus_tracker.patterns import Pattern
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.writer import INSERT_RAW, INSERT_REQUEST

type Outcome = Literal["first", "changed", "seen", "stale"]

# The first key of every advisory lock this module takes; the second is the pid.
LOCK_SPACE = 6  # Design note 0006.

LATEST = """
    SELECT first_seen, last_seen, content_hash FROM pattern_version
    WHERE pid = %s ORDER BY first_seen DESC LIMIT 1
"""
INSERT_VERSION = """
    INSERT INTO pattern_version (pid, first_seen, last_seen, content_hash, rtdir, dtrid, ln)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
"""
INSERT_POINT = """
    INSERT INTO pattern_point (pid, first_seen, seq, typ, stpid, stpnm, lat, lon, pdist)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
MOVE_LAST_SEEN = """
    UPDATE pattern_version SET last_seen = greatest(last_seen, %s) WHERE pid = %s AND first_seen = %s
"""


def content_hash(pattern: Pattern) -> str:
    """A SHA-256, in hex, of what a version and its points store: everything but the pid and the detour's `dtrpt`."""
    content = {
        "rtdir": pattern.rtdir,
        "dtrid": pattern.dtrid,
        "ln": pattern.ln,
        "points": [
            [point.seq, point.typ, point.stpid, point.stpnm, point.lat, point.lon, point.pdist]
            for point in pattern.points
        ],
    }
    return hashlib.sha256(json.dumps(content, separators=(",", ":")).encode()).hexdigest()


def store_pattern(
    conn: psycopg.Connection,
    pattern: Pattern,
    *,
    fetched_at: datetime,
    first_position: datetime | None = None,
) -> Outcome:
    """Store one fetched pattern against its pid's latest version, and say what that did.

    `fetched_at` is naive UTC, taken before the request. `first_position` is the `tmstmp` of the pid's
    earliest position: a first version starts there, or at `fetched_at` if that is earlier or there is none.
    It runs in the caller's transaction, which must commit to release the lock.
    """
    digest = content_hash(pattern)
    with conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_SPACE, pattern.pid))
        latest = cursor.execute(LATEST, (pattern.pid,)).fetchone()
        if latest is None:
            first_seen = fetched_at if first_position is None else min(first_position, fetched_at)
            insert_version(cursor, pattern, first_seen=first_seen, last_seen=fetched_at, digest=digest)
            return "first"
        first_seen, last_seen, stored_hash = latest
        if stored_hash == digest:
            cursor.execute(MOVE_LAST_SEEN, (fetched_at, pattern.pid, first_seen))
            return "seen"
        if fetched_at <= last_seen:
            return "stale"
        insert_version(cursor, pattern, first_seen=fetched_at, last_seen=fetched_at, digest=digest)
        return "changed"


def insert_version(
    cursor: psycopg.Cursor, pattern: Pattern, *, first_seen: datetime, last_seen: datetime, digest: str
) -> None:
    """Insert one version and all its points, waypoints included."""
    cursor.execute(
        INSERT_VERSION, (pattern.pid, first_seen, last_seen, digest, pattern.rtdir, pattern.dtrid, pattern.ln)
    )
    cursor.executemany(
        INSERT_POINT,
        [(pattern.pid, first_seen, p.seq, p.typ, p.stpid, p.stpnm, p.lat, p.lon, p.pdist) for p in pattern.points],
    )


def write_request(
    conn: psycopg.Connection,
    *,
    poll_id: UUID,
    request_number: int,
    record: RequestRecord[Pattern],
    first_positions: Mapping[int, datetime],
) -> Counter[Outcome]:
    """Commit one request's log row, raw body and patterns together, or none of them.

    `first_positions` maps a pid to its earliest position, for a pid that may have no version yet. The block
    commits only when no transaction is open on `conn`, so the watcher's connection is autocommit.

    Returns:
        How many of the request's patterns each outcome took.

    Raises:
        psycopg.Error: the write failed and was rolled back.
    """
    outcomes: Counter[Outcome] = Counter()
    with conn.transaction(), conn.cursor() as cursor:
        key = (poll_id, request_number)
        cursor.execute(
            INSERT_REQUEST,
            (
                *key,
                record.request.call,
                Jsonb(dict(record.request.params)),
                record.http_status,
                record.error,
                record.request_start_time,
                record.request_end_time,
            ),
        )
        if record.raw is not None:
            cursor.execute(INSERT_RAW, (*key, record.raw))
        for pattern in record.parsed:
            outcomes[
                store_pattern(
                    conn,
                    pattern,
                    fetched_at=record.request_start_time,
                    first_position=first_positions.get(pattern.pid),
                )
            ] += 1
    return outcomes
