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
"""

import json
import logging
import queue
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid5

import psycopg
from redis import Redis, RedisError

from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.errors import CallError, DailyLimitExceeded, KeyRejected
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle
from chicago_streets.ingest.gtfs.schedule import RouteTrips, next_departure
from chicago_streets.ingest.utils import CHICAGO
from chicago_streets.ingest.writer import PolledRequest

logger = logging.getLogger(__name__)

# The namespace of every poll_id. Fixed: a new one would give a replayed poll a new ID.
NAMESPACE = UUID("677c2b4d-2778-4412-9202-1539b35357b1")
CALL = "getvehicles"
GROUP_SIZE = 10  # The most routes one getvehicles request takes.

MIN_GAP = timedelta(seconds=30)
REPORT_EVERY = timedelta(seconds=30)  # About how often a bus reports.
NO_SCHEDULE_WAIT = timedelta(hours=1)

LAST_REQUEST = "poller:last_request"  # A hash: a group's routes, joined by commas, to its last dispatch.
BLOCKED_UNTIL = "poller:blocked_until"
COUNT_KEPT = timedelta(days=2)

type Group = tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class PollOutcome:
    """When the polled group is due again, and whether the poll blocks or stops the poller."""

    next_at: datetime
    blocked_until: datetime | None = None
    stop: bool = False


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
