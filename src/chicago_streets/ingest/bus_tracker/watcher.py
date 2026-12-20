"""The pattern watcher: the one process that fetches Bus Tracker's patterns and stores them, versioned.

The rules are in docs/design/0006-pattern-versions.md. Every `NEW_PID_EVERY` the watcher makes a pass:

- A new-pid pass fetches the pids in `positions` that have no stored version, looking back `NEW_PID_LOOKBACK`
  by `tmstmp`, so the query reads the newest positions through the key's index rather than the whole table.
- A sweep, at start and then every `SWEEP_EVERY`, fetches every stored pid, and every pid in all of
  `positions` with no version, whatever its age. So a pid the bounded pass missed, while the watcher or
  the writer was down, is found within the hour.

A pid's first version is backdated to its earliest position (`unknown_pids` reads it). `get_patterns` takes
up to `BATCH` pids a call. Each call's requests are written straight to Postgres, each as one transaction
(`pattern_store.write_request`), under a `poll_id` hashed from the call's pids and its dispatch time, as the
poller's are. They don't go through the positions stream: the watcher reads Postgres anyway to know what's
stored, and the stream's writer handles vehicles only. Each call's request count is added to the day's
count in Redis, as the poller's are, and goes on without it when Redis is down.

The watcher keeps nothing between passes but when the next sweep is due, so a restart sweeps again at once
and loses nothing. A rejected key or the daily limit ends the pass, and the next pass tries again.

`main` runs the watcher as a process (`python -m chicago_streets.ingest.bus_tracker.watcher`), and `run` is its loop,
until SIGTERM or SIGINT.
"""

import json
import logging
import os
import signal
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from uuid import UUID, uuid5

import httpx
import psycopg
from redis import Redis

from chicago_streets.database.connection import connect as connect_to
from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.client import MAX_IDS, CTABusAPI, read_key
from chicago_streets.ingest.bus_tracker.errors import CallError, DailyLimitExceeded, KeyRejected
from chicago_streets.ingest.bus_tracker.pattern_store import Outcome, write_request
from chicago_streets.ingest.bus_tracker.poller import count, log_unhandled
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.utils import configure_logging, read_service_settings, utc_now

logger = logging.getLogger(__name__)

# The namespace of every watcher poll_id. Fixed: a new one would give a replayed fetch a new ID.
NAMESPACE = UUID("a254ba68-4d64-4b64-9894-93a13bb23da8")
CALL = "getpatterns"
BATCH = MAX_IDS  # The most pids one getpatterns request takes.

NEW_PID_EVERY = timedelta(minutes=5)
SWEEP_EVERY = timedelta(hours=1)
NEW_PID_LOOKBACK = timedelta(hours=1)  # Well past the writer's usual lag of seconds.

# Each unknown pid and its earliest position, over all of positions: one full read of the table.
UNKNOWN_PIDS_ALL = """
    SELECT p.pid, min(p.tmstmp) FROM positions p
    WHERE NOT EXISTS (SELECT 1 FROM pattern_version v WHERE v.pid = p.pid)
    GROUP BY p.pid ORDER BY p.pid
"""
# The unknown pids among positions since a time, through the key's index (Postgres 18 skips over vid).
UNKNOWN_PIDS_SINCE = """
    SELECT DISTINCT p.pid FROM positions p
    WHERE p.tmstmp >= %s AND NOT EXISTS (SELECT 1 FROM pattern_version v WHERE v.pid = p.pid)
    ORDER BY p.pid
"""
EARLIEST_POSITIONS = "SELECT pid, min(tmstmp) FROM positions WHERE pid = ANY(%s) GROUP BY pid"
STORED_PIDS = "SELECT DISTINCT pid FROM pattern_version ORDER BY pid"


@dataclass(frozen=True, kw_only=True)
class PassResult:
    """What one pass did: pids asked for, calls and requests made, each outcome's count, and pids CTA lacked."""

    asked: int = 0
    calls: int = 0
    requests: int = 0
    outcomes: Counter[Outcome] = field(default_factory=Counter)
    empty: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    stopped_by: str | None = None


def poll_id(pids: tuple[str, ...], *, dispatched_at: datetime) -> UUID:
    """The ID of the fetch of `pids` dispatched at `dispatched_at` (naive UTC): a hash of the two."""
    name = json.dumps(
        {"call": CALL, "params": {"pid": ",".join(pids)}, "dispatched_at": dispatched_at.isoformat()},
        sort_keys=True,
    )
    return uuid5(NAMESPACE, name)


def unknown_pids(conn: psycopg.Connection, *, since: datetime | None) -> dict[int, datetime]:
    """The pids in `positions` with no stored version, each with its earliest position's `tmstmp`.

    With `since`, only pids with a position at or after it are looked for; their earliest position is still
    read from all of `positions`.
    """
    if since is None:
        return dict(conn.execute(UNKNOWN_PIDS_ALL).fetchall())
    pids = [pid for (pid,) in conn.execute(UNKNOWN_PIDS_SINCE, (since,)).fetchall()]
    if not pids:
        return {}
    return dict(conn.execute(EARLIEST_POSITIONS, (pids,)).fetchall())


def stored_pids(conn: psycopg.Connection) -> list[int]:
    """Every pid with a stored version."""
    return [pid for (pid,) in conn.execute(STORED_PIDS).fetchall()]


def batches(pids: Iterable[int]) -> list[tuple[str, ...]]:
    """`pids`, sorted, as text, in groups of up to `BATCH`."""
    ordered = [str(pid) for pid in sorted(set(pids))]
    return [tuple(ordered[start : start + BATCH]) for start in range(0, len(ordered), BATCH)]


def fetch(
    api: CTABusAPI,
    redis: Redis,
    conn: psycopg.Connection,
    pids: Iterable[int],
    *,
    first_positions: dict[int, datetime],
    clock: Callable[[], datetime] = utc_now,
    stopping: threading.Event | None = None,
) -> PassResult:
    """Fetch `pids` in batches and store each request, until done, stopped, or stopped by a key or limit error."""
    asked = calls = requests = 0
    outcomes: Counter[Outcome] = Counter()
    empty: list[str] = []
    failed: list[str] = []
    stopped_by = None
    for batch in batches(pids):
        if stopping is not None and stopping.is_set():
            break
        dispatched_at = clock()
        try:
            result = api.get_patterns(batch)
        except (KeyRejected, DailyLimitExceeded) as error:
            records, stopped_by = error.records, type(error).__name__
            failed += batch
        except CallError as error:
            logger.warning("fetch %s: %s", ",".join(batch), type(error).__name__)
            records = error.records
            failed += batch
        else:
            records = result.records
            empty += result.empty
            failed += result.failed
        asked, calls, requests = asked + len(batch), calls + 1, requests + len(records)
        count(redis, len(records), at=dispatched_at)
        fetch_id = poll_id(batch, dispatched_at=dispatched_at)
        for number, record in enumerate(records, start=1):
            outcomes += write_request(
                conn, poll_id=fetch_id, request_number=number, record=record, first_positions=first_positions
            )
        if stopped_by is not None:
            logger.error("fetch %s: %s; ending the pass", ",".join(batch), stopped_by)
            break
    return PassResult(
        asked=asked,
        calls=calls,
        requests=requests,
        outcomes=outcomes,
        empty=tuple(empty),
        failed=tuple(failed),
        stopped_by=stopped_by,
    )


def watch(
    api: CTABusAPI,
    redis: Redis,
    conn: psycopg.Connection,
    *,
    sweep: bool,
    clock: Callable[[], datetime] = utc_now,
    stopping: threading.Event | None = None,
) -> PassResult:
    """One pass: a sweep of every stored and unknown pid, or the unknown pids of the last `NEW_PID_LOOKBACK`."""
    unknown = unknown_pids(conn, since=None if sweep else clock() - NEW_PID_LOOKBACK)
    pids = [*unknown, *stored_pids(conn)] if sweep else list(unknown)
    result = fetch(api, redis, conn, pids, first_positions=unknown, clock=clock, stopping=stopping)
    log_pass("sweep" if sweep else "new pids", result, unknown=len(unknown))
    return result


def log_pass(kind: str, result: PassResult, *, unknown: int) -> None:
    """One line per pass, so the watcher's own log shows what each pass cost and stored."""
    if result.asked == 0:
        logger.debug("%s: no pids to fetch", kind)
        return
    stored = ", ".join(f"{outcome} {n}" for outcome, n in sorted(result.outcomes.items()))
    logger.info(
        "%s: %d pids (%d with no version), %d calls, %d requests; %s; no data for %d %s; failed %d %s",
        kind,
        result.asked,
        unknown,
        result.calls,
        result.requests,
        stored or "nothing stored",
        len(result.empty),
        list(result.empty),
        len(result.failed),
        list(result.failed),
    )


def run(
    api: CTABusAPI,
    redis: Redis,
    connect: Callable[[], psycopg.Connection],
    *,
    stopping: threading.Event,
    clock: Callable[[], datetime] = utc_now,
    every: timedelta = NEW_PID_EVERY,
) -> None:
    """Make a pass every `every` until `stopping` is set: a sweep at start and every `SWEEP_EVERY`.

    `connect` opens an autocommit connection, a new one each pass. A pass that fails on Postgres is logged and
    made again at the next tick; a failed sweep stays due.
    """
    next_sweep = clock()
    while not stopping.is_set():
        started = clock()
        sweep = started >= next_sweep
        try:
            with connect() as conn:
                watch(api, redis, conn, sweep=sweep, clock=clock, stopping=stopping)
        except psycopg.Error as error:
            # The type only: a connection error's message can echo the connection string.
            logger.warning("watcher: Postgres failed (%s); trying again in %s", type(error).__name__, every)
        else:
            if sweep:
                next_sweep = started + SWEEP_EVERY
        stopping.wait(every.total_seconds())


def main() -> int:
    """Run the watcher until SIGTERM or SIGINT, and return the exit status."""
    configure_logging()
    try:
        settings = read_service_settings(os.environ)
        key = read_key(os.environ)
    except (ConfigurationError, OSError) as error:
        logger.error(
            "watcher: configuration: %s", error if isinstance(error, ConfigurationError) else type(error).__name__
        )
        return 1
    stopping = threading.Event()
    for each in (signal.SIGTERM, signal.SIGINT):
        signal.signal(each, lambda signum, frame: stopping.set())

    connect = partial(connect_to, settings.database_url)

    try:
        with httpx.Client() as http:
            api = CTABusAPI(http=http, key=key, settings=RetrySettings())
            run(api, Redis.from_url(settings.redis_url), connect, stopping=stopping)
    except Exception as error:  # Logged without its message, which can hold a request URL and so the key.
        log_unhandled(error)
        return 1
    logger.info("watcher: stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
