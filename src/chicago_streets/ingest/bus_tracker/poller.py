"""The poller: Bus Tracker's vehicles for each group of routes, handed to the writer through a buffer.

The rules are in docs/design/0004-vehicle-positions.md. `groups` splits the schedule's bus routes,
busiest first, into groups of up to 10. `poll` makes one poll of one group: one `get_vehicles` call
under one `poll_id`. It hands every request the call sent to the buffer as a `PolledRequest`, a
request whose call raised included, and returns when the group is due again.

A group is next due at `max(last request + MIN_GAP, newest report + REPORT_EVERY)`. A group with no
vehicles waits for its routes' next departure in the schedule, or `NO_SCHEDULE_WAIT` when no schedule
has one. The daily limit blocks every group until midnight in Chicago. A rejected key stops the poller.

Redis keeps the time of each group's last request (`LAST_REQUEST`), the end of a daily-limit block
(`BLOCKED_UNTIL`) and each day's request count (`request_count_key`). A poll goes on when Redis is down:
the request log can rebuild the count.

`poll` runs in the poller's thread pool, one poll per thread, with one shared `httpx.Client`. It
shares only Redis, whose commands are atomic, and the buffer, a `queue.Queue`. When the buffer is
full, `poll` waits for room.

`main` runs the poller as a process. `load_groups` reads the groups once, waiting for Postgres and a
schedule. `start_times` reads from Redis when each group is due and any daily-limit block, and logs each
group's last request, so a gap shows in the poller's own log. `run` is the loop: every `TICK` it
dispatches the groups that are due to the thread pool, unless a block is running or the buffer is full.
The sender thread (`send`) moves the buffer to the stream, trying a request again every `SEND_RETRY`
while Redis is down. On a stop (SIGTERM or SIGINT, a rejected key, or an exception the loop doesn't
expect) the loop dispatches nothing more, lets the polls in flight finish, and gives the buffer up to
`DRAIN_WAIT` to reach the stream.

Every way out of `main` logs one line, `stop: <cause>; <drain outcome>; exit <status>`. A rejected key
exits 1, and Redis keeps a short SHA-256 of that key (`KEY_REJECTED`). Compose restarts the poller
whatever its exit status, so a poller that starts with a key already rejected doesn't poll: it logs when
the key was rejected and waits for a stop. A new key file and a restart start polling again.
"""

import hashlib
import json
import logging
import os
import queue
import signal
import sys
import threading
import time as clock_time
import traceback
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import cast
from uuid import UUID, uuid5

import httpx
import psycopg
from redis import Redis, RedisError

from chicago_streets.database.connection import connect as connect_to
from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.client import CTABusAPI, read_key
from chicago_streets.ingest.bus_tracker.errors import CallError, DailyLimitExceeded, KeyRejected
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.bus_tracker.stream import add
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle
from chicago_streets.ingest.bus_tracker.writer import PolledRequest
from chicago_streets.ingest.gtfs.schedule import RouteTrips, bus_routes, next_departure
from chicago_streets.ingest.utils import (
    CHICAGO,
    ServiceSettings,
    configure_logging,
    read_service_settings,
    utc_now,
)

logger = logging.getLogger(__name__)

# The namespace of every poll_id. Fixed: a new one would give a replayed poll a new ID.
NAMESPACE = UUID("677c2b4d-2778-4412-9202-1539b35357b1")
CALL = "getvehicles"
GROUP_SIZE = 10  # The most routes one getvehicles request takes.

MIN_GAP = timedelta(seconds=30)
REPORT_EVERY = timedelta(seconds=30)  # About how often a bus reports.
NO_SCHEDULE_WAIT = timedelta(hours=1)

BUFFER_SIZE = 2000  # About an hour of requests, at 13 groups every 30 s.
TICK = 1.0  # Seconds between the loop's looks at what is due.
SEND_RETRY = 1.0  # Seconds between tries of one request while Redis is down.
DRAIN_WAIT = 30.0  # Seconds the buffer gets to reach the stream on a stop.

LAST_REQUEST = "poller:last_request"  # A hash: a group's routes, joined by commas, to its last dispatch.
BLOCKED_UNTIL = "poller:blocked_until"
KEY_REJECTED = "poller:key_rejected"  # A hash: `key`, a short SHA-256 of the key CTA rejected, and `at`, when.
COUNT_KEPT = timedelta(days=2)

type Group = tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class PollOutcome:
    """When the polled group is due again, and whether the poll blocks or stops the poller."""

    next_at: datetime
    blocked_until: datetime | None = None
    stop: bool = False


@dataclass(frozen=True, kw_only=True)
class Stopped:
    """How `run` ended: by a rejected key, by an exception it didn't expect, or else by a stop from outside.

    `unsent` is the number of requests the drain left in the buffer.
    """

    key_rejected: bool = False
    error: Exception | None = None
    unsent: int = 0


def groups(routes: list[RouteTrips]) -> list[Group]:
    """`routes`, busiest first as `bus_routes` ranks them, in groups of up to `GROUP_SIZE`."""
    ids = [route.route_id for route in routes]
    return [tuple(ids[start : start + GROUP_SIZE]) for start in range(0, len(ids), GROUP_SIZE)]


def group_key(group: Group) -> str:
    """The group's routes, joined by commas as the request sends them."""
    return ",".join(group)


def poll_id(group: Group, *, dispatched_at: datetime) -> UUID:
    """The ID of the poll of `group` dispatched at `dispatched_at` (naive UTC): a hash of the two."""
    name = json.dumps(
        {"call": CALL, "params": {"rt": group_key(group)}, "dispatched_at": dispatched_at.isoformat()},
        sort_keys=True,
    )
    return uuid5(NAMESPACE, name)


def next_request(*, last_request: datetime, newest_report: datetime) -> datetime:
    """When a group with vehicles is due: `MIN_GAP` after its last request, or when its newest bus reports again."""
    return max(last_request + MIN_GAP, newest_report + REPORT_EVERY)


def request_count_key(at: datetime) -> str:
    """The key of the request count for the day in Chicago that holds `at` (naive UTC)."""
    day = at.replace(tzinfo=UTC).astimezone(CHICAGO).date()
    return f"bus_tracker:requests:{day.isoformat()}"


def next_chicago_midnight(at: datetime) -> datetime:
    """The first midnight in Chicago after `at`, both naive UTC."""
    day = at.replace(tzinfo=UTC).astimezone(CHICAGO).date()
    midnight = datetime.combine(day + timedelta(days=1), time(), tzinfo=CHICAGO)
    return midnight.astimezone(UTC).replace(tzinfo=None)


def poll(
    api: CTABusAPI,
    redis: Redis,
    buffer: queue.Queue[PolledRequest],
    group: Group,
    *,
    dispatched_at: datetime,
    connect: Callable[[], psycopg.Connection],
) -> PollOutcome:
    """Poll `group` once, hand every request to `buffer`, and say when the group is due again.

    `dispatched_at` is naive UTC. `connect` opens a connection to the schedule, used only when the
    group has no vehicles.
    """
    key = group_key(group)
    remember(lambda: redis.hset(LAST_REQUEST, key, dispatched_at.isoformat()))
    outcome = PollOutcome(next_at=dispatched_at + MIN_GAP)
    try:
        result = api.get_vehicles(group)
    except KeyRejected as error:
        logger.error("poll %s: key rejected; stopping", key)
        records, outcome = error.records, PollOutcome(next_at=outcome.next_at, stop=True)
    except DailyLimitExceeded as error:
        blocked_until = next_chicago_midnight(dispatched_at)
        logger.error("poll %s: daily limit reached; blocked until %s UTC", key, blocked_until.isoformat())
        remember(lambda: redis.set(BLOCKED_UNTIL, blocked_until.isoformat()))
        records, outcome = error.records, PollOutcome(next_at=blocked_until, blocked_until=blocked_until)
    except CallError as error:
        logger.warning("poll %s: %s", key, type(error).__name__)
        records = error.records
    else:
        records = result.records
        if result.vehicles:
            newest = max(vehicle.tmstmp for vehicle in result.vehicles)
            outcome = PollOutcome(next_at=next_request(last_request=dispatched_at, newest_report=newest))
        elif not result.failed_routes:
            outcome = PollOutcome(next_at=wait_for_schedule(connect, group, dispatched_at=dispatched_at))
    count(redis, len(records), at=dispatched_at)
    hand_on(buffer, records, poll_id=poll_id(group, dispatched_at=dispatched_at))
    return outcome


def wait_for_schedule(connect: Callable[[], psycopg.Connection], group: Group, *, dispatched_at: datetime) -> datetime:
    """When an empty group is due: its next departure, `NO_SCHEDULE_WAIT` without one, `MIN_GAP` without Postgres."""
    try:
        with connect() as conn:
            departure = next_departure(conn, route_ids=list(group), after=dispatched_at)
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.warning("poll %s: schedule not read (%s)", group_key(group), type(error).__name__)
        return dispatched_at + MIN_GAP
    if departure is None:
        return dispatched_at + NO_SCHEDULE_WAIT
    return max(dispatched_at + MIN_GAP, departure)


def count(redis: Redis, requests: int, *, at: datetime) -> None:
    """Add `requests` to the day's count, kept for `COUNT_KEPT`."""
    key = request_count_key(at)

    def add() -> None:
        with redis.pipeline(transaction=True) as pipe:
            pipe.incrby(key, requests)
            pipe.expire(key, COUNT_KEPT)
            pipe.execute()

    remember(add)


def remember(write: Callable[[], object]) -> None:
    """Run one write to Redis, and go on without it if Redis is down."""
    try:
        write()
    except RedisError as error:
        logger.warning("redis: not written (%s)", type(error).__name__)


def hand_on(buffer: queue.Queue[PolledRequest], records: tuple[RequestRecord[Vehicle], ...], *, poll_id: UUID) -> None:
    """Put each request on `buffer`, numbered from 1 in the order sent, waiting while the buffer is full."""
    for number, record in enumerate(records, start=1):
        buffer.put(PolledRequest(poll_id=poll_id, request_number=number, record=record))


def send(redis: Redis, buffer: queue.Queue[PolledRequest]) -> None:
    """The sender thread: add each request in `buffer` to the stream, in order, for as long as the process runs."""
    while True:
        polled = buffer.get()
        send_one(redis, polled)
        buffer.task_done()


def send_one(redis: Redis, polled: PolledRequest, *, sleep: Callable[[float], None] = clock_time.sleep) -> None:
    """Add one request to the stream, trying again every `SEND_RETRY` while Redis is down.

    Only the first failure of an outage is logged.
    """
    down = False
    while True:
        try:
            add(redis, polled)
        except RedisError as error:
            if not down:
                logger.warning("redis: stream not written (%s); trying every %s s", type(error).__name__, SEND_RETRY)
                down = True
            sleep(SEND_RETRY)
            continue
        if down:
            logger.info("redis: stream written again")
        return


def drain(buffer: queue.Queue[PolledRequest], *, timeout: float) -> bool:
    """Wait up to `timeout` seconds for every request in `buffer` to be sent. Returns whether they were."""
    waiter = threading.Thread(target=buffer.join, daemon=True)
    waiter.start()
    waiter.join(timeout)
    return not waiter.is_alive()


def unsent_after_drain(buffer: queue.Queue[PolledRequest], *, timeout: float) -> int:
    """Drain `buffer` for up to `timeout` seconds, and return how many requests were not sent."""
    return 0 if drain(buffer, timeout=timeout) else buffer.unfinished_tasks


def load_groups(
    connect: Callable[[], psycopg.Connection],
    *,
    stopping: threading.Event,
    clock: Callable[[], datetime] = utc_now,
    retry: float = MIN_GAP.total_seconds(),
) -> list[Group]:
    """Today's bus routes in groups, read again every `retry` seconds until Postgres answers with a schedule.

    Empty if `stopping` is set first.
    """
    while not stopping.is_set():
        now = clock()
        today = now.replace(tzinfo=UTC).astimezone(CHICAGO).date()
        try:
            with connect() as conn:
                routes = bus_routes(conn, service_date=today, observed_at=now)
        except psycopg.Error as error:
            # The type only: a connection error's message can echo the connection string.
            logger.warning("groups: Postgres failed (%s); trying again in %s s", type(error).__name__, retry)
        else:
            if routes:
                found = groups(routes)
                logger.info("groups: %d routes in %d groups", len(routes), len(found))
                return found
            logger.warning("groups: no schedule covers %s; trying again in %s s", today.isoformat(), retry)
        stopping.wait(retry)
    return []


def start_times(redis: Redis, groups: list[Group], *, now: datetime) -> tuple[dict[Group, datetime], datetime | None]:
    """When each group is first due, and the end of a daily-limit block still running at `now`.

    A group is due `MIN_GAP` after its last request, or at once with none. If Redis is down, every
    group waits `MIN_GAP`.
    """
    try:
        # redis-py types replies for every protocol at once; this client doesn't decode, so they are bytes.
        last = cast("dict[bytes, bytes]", redis.hgetall(LAST_REQUEST))
        blocked = cast("bytes | None", redis.get(BLOCKED_UNTIL))
    except RedisError as error:
        logger.warning("redis: start times not read (%s); waiting %s", type(error).__name__, MIN_GAP)
        return {group: now + MIN_GAP for group in groups}, None
    due: dict[Group, datetime] = {}
    for group in groups:
        sent = last.get(group_key(group).encode())
        last_request = None if sent is None else datetime.fromisoformat(sent.decode())
        log_last_request(group, last_request, now=now)
        due[group] = now if last_request is None else last_request + MIN_GAP
    blocked_until = None if blocked is None else datetime.fromisoformat(blocked.decode())
    if blocked_until is not None and blocked_until > now:
        logger.warning("start: daily limit blocks polling until %s UTC", blocked_until.isoformat())
        return due, blocked_until
    return due, None


def log_last_request(group: Group, last_request: datetime | None, *, now: datetime) -> None:
    """Log when `group` was last requested and how long ago, so a gap shows in the poller's own log."""
    if last_request is None:
        logger.info("start: group %s: no request recorded", group_key(group))
        return
    ago = timedelta(seconds=int((now - last_request).total_seconds()))
    logger.info("start: group %s: last request %s UTC, %s ago", group_key(group), last_request.isoformat(), ago)


def run(
    api: CTABusAPI,
    redis: Redis,
    buffer: queue.Queue[PolledRequest],
    pool: ThreadPoolExecutor,
    groups: list[Group],
    *,
    connect: Callable[[], psycopg.Connection],
    stopping: threading.Event,
    clock: Callable[[], datetime] = utc_now,
    tick: float = TICK,
    drain_wait: float = DRAIN_WAIT,
) -> Stopped:
    """Poll `groups` as they fall due until `stopping` is set, a poll stops the poller, or an exception.

    Whatever ends it, the polls in flight finish and the buffer gets `drain_wait` seconds to reach the stream.
    """
    in_flight: dict[Future[PollOutcome], Group] = {}
    key_rejected, error = False, None
    try:
        key_rejected = poll_until_stopped(
            api, redis, buffer, pool, groups, in_flight, connect=connect, stopping=stopping, clock=clock, tick=tick
        )
    except Exception as caught:  # Any exception: the stop line names its type, and the poller exits 1.
        error = caught
        stopping.set()
    wait_for(in_flight)
    return Stopped(key_rejected=key_rejected, error=error, unsent=unsent_after_drain(buffer, timeout=drain_wait))


def poll_until_stopped(
    api: CTABusAPI,
    redis: Redis,
    buffer: queue.Queue[PolledRequest],
    pool: ThreadPoolExecutor,
    groups: list[Group],
    in_flight: dict[Future[PollOutcome], Group],
    *,
    connect: Callable[[], psycopg.Connection],
    stopping: threading.Event,
    clock: Callable[[], datetime],
    tick: float,
) -> bool:
    """`run`'s loop, which adds each poll it dispatches to `in_flight`. Returns whether a key was rejected."""
    due, blocked_until = start_times(redis, groups, now=clock())
    key_rejected = False
    while not stopping.is_set():
        for future in [future for future in in_flight if future.done()]:
            group = in_flight.pop(future)
            outcome = future.result()
            due[group] = outcome.next_at
            blocked_until = outcome.blocked_until or blocked_until
            if outcome.stop:
                key_rejected = True
                stopping.set()
        now = clock()
        if blocked_until is not None and now >= blocked_until:
            blocked_until = None
        if not stopping.is_set() and blocked_until is None and not buffer.full():
            busy = set(in_flight.values())
            for group in groups:
                if group not in busy and due[group] <= now:
                    future = pool.submit(poll, api, redis, buffer, group, dispatched_at=now, connect=connect)
                    in_flight[future] = group
        stopping.wait(tick)
    return key_rejected


def key_fingerprint(key: str) -> str:
    """A short SHA-256 of `key`: enough to tell one key from another, never the key."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def remember_rejection(redis: Redis, key: str, *, at: datetime) -> None:
    """Keep in Redis that CTA rejected `key` at `at` (naive UTC)."""
    remember(lambda: redis.hset(KEY_REJECTED, mapping={"key": key_fingerprint(key), "at": at.isoformat()}))


def rejected_at(redis: Redis, key: str) -> datetime | None:
    """When CTA rejected `key`, if Redis keeps that it did. None for another key, or if Redis is down."""
    try:
        marker = cast("dict[bytes, bytes]", redis.hgetall(KEY_REJECTED))
    except RedisError as error:
        logger.warning("redis: rejected key not read (%s)", type(error).__name__)
        return None
    if marker.get(b"key") != key_fingerprint(key).encode() or b"at" not in marker:
        return None
    return datetime.fromisoformat(marker[b"at"].decode())


def stop_line(cause: str, *, status: int, unsent: int | None = None) -> int:
    """Log the one line every way out of `main` leaves, naming its cause, and return `status`.

    `unsent` is the drain's outcome: None when nothing was polled, so there was nothing to drain.
    """
    if unsent is None:
        drained = "nothing polled"
    elif unsent == 0:
        drained = "every request sent to the stream"
    else:
        drained = f"{unsent} requests not sent to the stream in {DRAIN_WAIT:g} s"
    logger.log(logging.INFO if status == 0 else logging.ERROR, "stop: %s; %s; exit %d", cause, drained, status)
    return status


def log_unhandled(error: Exception) -> None:
    """Log an exception's type and frames, but not its message, which can hold a request URL and so the key."""
    frames = "".join(traceback.format_tb(error.__traceback__))
    logger.error("unhandled %s, raised at:\n%s", type(error).__name__, frames.rstrip())


def serve(settings: ServiceSettings, key: str, *, stopping: threading.Event, received: list[str]) -> int:
    """Poll until a stop, and return the exit status. `received` names the signals that set `stopping`."""

    def stopped_by() -> str:
        return received[0] if received else "stop requested"

    connect = partial(connect_to, settings.database_url)

    redis = Redis.from_url(settings.redis_url)
    rejected = rejected_at(redis, key)
    if rejected is not None:
        logger.error(
            "start: CTA rejected this key at %s UTC; not polling. Replace the key file and restart the poller.",
            rejected.isoformat(),
        )
        while not stopping.wait(TICK):
            pass
        return stop_line(f"{stopped_by()} while waiting for a new key", status=1)
    found = load_groups(connect, stopping=stopping)
    if not found:
        return stop_line(f"{stopped_by()} before the first poll", status=0)
    buffer: queue.Queue[PolledRequest] = queue.Queue(maxsize=BUFFER_SIZE)
    threading.Thread(target=send, args=(redis, buffer), daemon=True, name="sender").start()
    # The client is closed only after the pool has shut down, so no thread is using it.
    with httpx.Client() as http, ThreadPoolExecutor(max_workers=len(found)) as pool:
        api = CTABusAPI(http=http, key=key, settings=RetrySettings())
        ended = run(api, redis, buffer, pool, found, connect=connect, stopping=stopping)
    if ended.error is not None:
        log_unhandled(ended.error)
        return stop_line(f"unhandled {type(ended.error).__name__}", status=1, unsent=ended.unsent)
    if ended.key_rejected:
        remember_rejection(redis, key, at=utc_now())
        return stop_line("key rejected", status=1, unsent=ended.unsent)
    return stop_line(stopped_by(), status=0, unsent=ended.unsent)


def main() -> int:
    """Run the poller until SIGTERM, SIGINT or a rejected key, and return the exit status."""
    configure_logging()
    try:
        settings = read_service_settings(os.environ)
        key = read_key(os.environ)
    except (ConfigurationError, OSError) as error:
        cause = error if isinstance(error, ConfigurationError) else type(error).__name__
        return stop_line(f"configuration: {cause}", status=1)
    stopping = threading.Event()
    received: list[str] = []

    def on_signal(signum: int, frame: object) -> None:
        received.append(signal.Signals(signum).name)
        stopping.set()

    for each in (signal.SIGTERM, signal.SIGINT):
        signal.signal(each, on_signal)
    try:
        return serve(settings, key, stopping=stopping, received=received)
    except Exception as error:  # Outside the loop: groups, Redis or the HTTP client failed in a way not expected.
        log_unhandled(error)
        return stop_line(f"unhandled {type(error).__name__}", status=1)


if __name__ == "__main__":
    sys.exit(main())
