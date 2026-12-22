"""The predictions poller: CTA's own arrival predictions for every bus in service, kept as #54's benchmark.

Every `EVERY` the poller makes a pass. It reads the buses that reported in the last `IN_SERVICE` from
`positions`, and asks `getpredictions` for them by vehicle, `MAX_IDS` a call. A bus's answer is a prediction
for each stop it has still to reach, about 30 minutes ahead, so it joins the label (`datasets.labels`) on
`(vid, stpid)` with no stop list to keep.

Each call's requests are written straight to Postgres, each as one transaction: its `request_log` row and
its raw body, under a `poll_id` hashed from the call's vehicles and its dispatch time, as the watcher's are.
The predictions are not parsed into a table here. A body for 10 buses is about 140 KB, about 25 KB once
Postgres compresses it, so the raw bodies cost about 0.9 GB a day where a table of every prediction would
cost about 2.4 GB. The table is built from the raw bodies when #54 needs it.

The key's daily budget is shared with the positions poller, which must never be starved. Before each call
the poller reads the day's count from Redis and ends the pass once it reaches `CEILING`. When Redis can't
be read, the pass ends too: predictions are the one use of the key that can be given up. Each call's
request count is added to the day's count, as the positions poller's are. The daily limit ends the pass
and holds the poller until midnight in Chicago; a rejected key ends the pass, and the next pass tries again.

When Postgres is down, the pass is skipped, and those predictions are never fetched: CTA has no replay.

`main` runs the poller as a process (`python -m chicago_streets.ingest.bus_tracker.cta_predictions`), and `run` is its
loop, until SIGTERM or SIGINT.
"""

import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import cast
from uuid import UUID, uuid5

import httpx
import psycopg
from psycopg.types.json import Jsonb
from redis import Redis, RedisError

from chicago_streets.database.connection import connect as connect_to
from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.client import MAX_IDS, CTABusAPI, read_key
from chicago_streets.ingest.bus_tracker.errors import CallError, DailyLimitExceeded, KeyRejected
from chicago_streets.ingest.bus_tracker.poller import count, log_unhandled, next_chicago_midnight, request_count_key
from chicago_streets.ingest.bus_tracker.predictions import Prediction
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.bus_tracker.writer import INSERT_RAW, INSERT_REQUEST
from chicago_streets.ingest.utils import configure_logging, read_service_settings, utc_now

logger = logging.getLogger(__name__)

# The namespace of every predictions poll_id. Fixed: a new one would give a replayed call a new ID.
NAMESPACE = UUID("0b8f7f0e-5d0c-4c43-9a43-6d2b1c1f5e54")
CALL = "getpredictions"

# Measured on Thursday 2026-12-17: every 3 minutes is about 36,000 requests a day; every 2 minutes would
# be about 54,000, too close to the 100,000 limit beside the positions poller's 35,000.
EVERY = timedelta(minutes=3)
IN_SERVICE = timedelta(minutes=2)  # A bus reports about every 30 s, and the writer's lag is seconds.
CEILING = 90_000  # Requests in the day, all services together, after which predictions stop for the day.

# The buses with a position since a time, through the key's index (Postgres 18 skips over vid).
IN_SERVICE_VIDS = "SELECT DISTINCT vid FROM positions WHERE tmstmp >= %s ORDER BY vid"


@dataclass(frozen=True, kw_only=True)
class PassResult:
    """What one pass did: buses asked for, calls and requests made, predictions returned, and why it ended early."""

    asked: int = 0
    calls: int = 0
    requests: int = 0
    predictions: int = 0
    failed: tuple[str, ...] = ()
    stopped_by: str | None = None


def poll_id(vids: tuple[str, ...], *, dispatched_at: datetime) -> UUID:
    """The ID of the call for `vids` dispatched at `dispatched_at` (naive UTC): a hash of the two."""
    name = json.dumps(
        {"call": CALL, "params": {"vid": ",".join(vids)}, "dispatched_at": dispatched_at.isoformat()},
        sort_keys=True,
    )
    return uuid5(NAMESPACE, name)


def in_service(conn: psycopg.Connection, *, now: datetime) -> list[str]:
    """The buses with a position in the `IN_SERVICE` before `now`, sorted."""
    return [vid for (vid,) in conn.execute(IN_SERVICE_VIDS, (now - IN_SERVICE,)).fetchall()]


def batches(vids: Iterable[str]) -> list[tuple[str, ...]]:
    """`vids`, sorted, in groups of up to `MAX_IDS`."""
    ordered = sorted(set(vids))
    return [tuple(ordered[start : start + MAX_IDS]) for start in range(0, len(ordered), MAX_IDS)]


def spent_today(redis: Redis, *, at: datetime) -> int | None:
    """The day's request count so far, all services together. None if Redis can't be read."""
    try:
        value = cast("bytes | None", redis.get(request_count_key(at)))
    except RedisError as error:
        logger.warning("redis: count not read (%s)", type(error).__name__)
        return None
    return 0 if value is None else int(value)


def write_request(
    conn: psycopg.Connection, *, poll_id: UUID, request_number: int, record: RequestRecord[Prediction]
) -> None:
    """Commit one request's log row and raw body together, or neither. `conn` is autocommit."""
    key = (poll_id, request_number)
    with conn.transaction(), conn.cursor() as cursor:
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


def fetch(
    api: CTABusAPI,
    redis: Redis,
    conn: psycopg.Connection,
    vids: Iterable[str],
    *,
    clock: Callable[[], datetime] = utc_now,
    stopping: threading.Event | None = None,
    ceiling: int = CEILING,
) -> PassResult:
    """Ask for `vids`' predictions in batches and store each request, until done, stopped, or out of budget."""
    asked = calls = requests = predictions = 0
    failed: list[str] = []
    stopped_by = None
    for batch in batches(vids):
        if stopping is not None and stopping.is_set():
            break
        dispatched_at = clock()
        spent = spent_today(redis, at=dispatched_at)
        if spent is None or spent >= ceiling:
            stopped_by = "count unread" if spent is None else "ceiling"
            logger.warning("fetch: %s; ending the pass (%s requests today)", stopped_by, spent)
            break
        try:
            result = api.get_predictions_by_vehicle(batch)
        except (KeyRejected, DailyLimitExceeded) as error:
            records, stopped_by = error.records, type(error).__name__
            failed += batch
        except CallError as error:
            logger.warning("fetch %s: %s", ",".join(batch), type(error).__name__)
            records = error.records
            failed += batch
        else:
            records = result.records
            predictions += len(result.predictions)
            failed += result.failed
        asked, calls, requests = asked + len(batch), calls + 1, requests + len(records)
        count(redis, len(records), at=dispatched_at)
        call_id = poll_id(batch, dispatched_at=dispatched_at)
        for number, record in enumerate(records, start=1):
            write_request(conn, poll_id=call_id, request_number=number, record=record)
        if stopped_by is not None:
            logger.error("fetch %s: %s; ending the pass", ",".join(batch), stopped_by)
            break
    return PassResult(
        asked=asked,
        calls=calls,
        requests=requests,
        predictions=predictions,
        failed=tuple(failed),
        stopped_by=stopped_by,
    )


def make_pass(
    api: CTABusAPI,
    redis: Redis,
    conn: psycopg.Connection,
    *,
    clock: Callable[[], datetime] = utc_now,
    stopping: threading.Event | None = None,
    ceiling: int = CEILING,
) -> PassResult:
    """One pass: the predictions of every bus in service."""
    started = clock()
    vids = in_service(conn, now=started)
    result = fetch(api, redis, conn, vids, clock=clock, stopping=stopping, ceiling=ceiling)
    logger.info(
        "pass: %d buses, %d calls, %d requests, %d predictions, %d failed, %.0f s%s",
        result.asked,
        result.calls,
        result.requests,
        result.predictions,
        len(result.failed),
        (clock() - started).total_seconds(),
        "" if result.stopped_by is None else f"; ended by {result.stopped_by}",
    )
    return result


def run(
    api: CTABusAPI,
    redis: Redis,
    connect: Callable[[], psycopg.Connection],
    *,
    stopping: threading.Event,
    clock: Callable[[], datetime] = utc_now,
    every: timedelta = EVERY,
) -> None:
    """Start a pass every `every` until `stopping` is set; after the daily limit, wait for midnight in Chicago.

    `connect` opens an autocommit connection, a new one each pass. A pass that fails on Postgres is logged and
    skipped. A pass that runs longer than `every` is followed by the next at once.
    """
    while not stopping.is_set():
        started = clock()
        next_at = started + every
        try:
            with connect() as conn:
                result = make_pass(api, redis, conn, clock=clock, stopping=stopping)
        except psycopg.Error as error:
            # The type only: a connection error's message can echo the connection string.
            logger.warning("predictions: Postgres failed (%s); pass skipped", type(error).__name__)
        else:
            if result.stopped_by == "DailyLimitExceeded":
                next_at = next_chicago_midnight(started)
                logger.error("predictions: daily limit reached; waiting until %s UTC", next_at.isoformat())
        stopping.wait(max(0.0, (next_at - clock()).total_seconds()))


def main() -> int:
    """Run the predictions poller until SIGTERM or SIGINT, and return the exit status."""
    configure_logging()
    try:
        settings = read_service_settings(os.environ)
        key = read_key(os.environ)
    except (ConfigurationError, OSError) as error:
        logger.error(
            "predictions: configuration: %s",
            error if isinstance(error, ConfigurationError) else type(error).__name__,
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
    logger.info("predictions: stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
