"""The stream between the poller and the writer: polled requests on a Redis Stream, as JSON.

The rules are in docs/design/0004-vehicle-positions.md. The poller `add`s each `PolledRequest` to
`STREAM`. The writer reads them in the consumer group `GROUP`, as the one consumer `CONSUMER`, and
`consume` makes one pass: its own pending entries first, then one new entry. An entry written to
Postgres is acked and deleted together, so the stream holds only entries not yet written.

An entry is read only while Postgres answers. A lost connection ends the pass and leaves the entry
pending, so a Postgres outage never counts against an entry. An entry that fails any other way stays
pending and is tried again on the next pass. Once it has been delivered `MAX_DELIVERIES` times, it is
moved to `DEAD_STREAM` with its error's class name, so one entry that can never be written doesn't
block the ones behind it.

Redis is capped (`maxmemory`, `noeviction`; see `compose.yaml`). A full Redis refuses `XADD` but still
serves reads, acks and deletes, so the writer drains it as usual. Two writes of its own could block that
drain, and neither does: making a group that exists, and moving an entry to `DEAD_STREAM`, which waits for
a later pass.

`main` runs the writer as a process (`python -m chicago_streets.ingest.bus_tracker.stream`), and `run` is its
loop: it makes the group, then makes passes until SIGTERM. When Postgres or Redis is down, it waits
`RECONNECT_WAIT` and tries again, opening a new connection to Postgres.

`encode` writes a request as JSON: the body as base64, its times as ISO strings, and each vehicle as
`Vehicle.to_json_stored` writes it. `decode` reads it back. The Redis client must not decode responses:
entries are read as bytes.
"""

import base64
import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import cast
from uuid import UUID

import psycopg
from redis import Redis, RedisError, ResponseError
from redis.exceptions import OutOfMemoryError

from chicago_streets.database.connection import connect as connect_to
from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle
from chicago_streets.ingest.bus_tracker.writer import PolledRequest, write_request
from chicago_streets.ingest.utils import configure_logging, read_service_settings

logger = logging.getLogger(__name__)

STREAM = "positions"
DEAD_STREAM = "positions-dead"
GROUP = "writers"
# One writer (note 0004), under a fixed name: a restarted writer reads its own pending entries.
CONSUMER = "writer"
FIELD = b"polled"
MAX_DELIVERIES = 5
WAIT_MS = 1000  # A pass waits this long for a new entry, so a stop is seen within about a second.
RECONNECT_WAIT = 5.0  # Seconds between tries while Postgres or Redis is down.


def encode(polled: PolledRequest) -> str:
    """A polled request as the JSON a stream entry holds."""
    record = polled.record
    return json.dumps(
        {
            "poll_id": str(polled.poll_id),
            "request_number": polled.request_number,
            "call": record.request.call,
            "params": dict(record.request.params),
            "raw": None if record.raw is None else base64.b64encode(record.raw).decode(),
            "http_status": record.http_status,
            "error": record.error,
            "request_start_time": record.request_start_time.isoformat(),
            "request_end_time": record.request_end_time.isoformat(),
            "parsed": [vehicle.to_json_stored() for vehicle in record.parsed],
        }
    )


def decode(data: bytes | str) -> PolledRequest:
    """The polled request `encode` wrote.

    Raises:
        ValueError, KeyError or TypeError: `data` is not what `encode` writes.
    """
    entry = json.loads(data)
    return PolledRequest(
        poll_id=UUID(entry["poll_id"]),
        request_number=entry["request_number"],
        record=RequestRecord(
            request=RequestArgs(call=entry["call"], params=entry["params"]),
            raw=None if entry["raw"] is None else base64.b64decode(entry["raw"]),
            http_status=entry["http_status"],
            error=entry["error"],
            request_start_time=datetime.fromisoformat(entry["request_start_time"]),
            request_end_time=datetime.fromisoformat(entry["request_end_time"]),
            parsed=tuple(Vehicle.from_json_stored(vehicle) for vehicle in entry["parsed"]),
        ),
    )


def add(redis: Redis, polled: PolledRequest) -> None:
    """Append one polled request to the stream."""
    redis.xadd(STREAM, {FIELD: encode(polled)})


def ensure_group(redis: Redis) -> None:
    """Create the writers' group, and the stream if it doesn't exist. A group that exists is left as it is.

    A full Redis refuses `XGROUP CREATE` with an OOM error even when the group exists, so the group is
    looked for then: a writer started while Redis is full must still drain the stream.
    """
    try:
        redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except OutOfMemoryError:
        if not has_group(redis):
            raise
    except ResponseError as error:
        if not str(error).startswith("BUSYGROUP"):
            raise


def has_group(redis: Redis) -> bool:
    """Whether the stream exists and has the writers' group."""
    if not redis.exists(STREAM):
        return False
    groups = cast("list[dict[str, object]]", redis.xinfo_groups(STREAM))
    return any(group["name"] == GROUP.encode() for group in groups)


def consume(redis: Redis, conn: psycopg.Connection, *, block_ms: int) -> int:
    """One pass of the writer: its pending entries, then one new entry, waiting up to `block_ms` for it.

    Entries are read one at a time, so a connection lost mid-pass counts a delivery against one entry only.

    Returns:
        The number of entries written.

    Raises:
        psycopg.OperationalError: Postgres is down or the connection was lost. Nothing more is read.
    """

    def read(after: bytes | str, block: int | None = None) -> tuple[bytes, dict[bytes, bytes]] | None:
        # `after` is "0" or an entry ID to read this consumer's pending entries, or ">" for a new one.
        # redis-py types the reply of every protocol at once; with RESP2, its default, it is this list.
        streams = cast(
            "list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]]",
            redis.xreadgroup(GROUP, CONSUMER, {STREAM: after}, count=1, block=block),
        )
        entries = streams[0][1] if streams else []
        return entries[0] if entries else None

    conn.execute("SELECT 1")  # Read nothing while Postgres is down, so an outage adds no deliveries.
    written = 0
    pending = read("0")
    while pending is not None:
        entry_id, fields = pending
        written += write_entry(redis, conn, entry_id, fields)
        pending = read(entry_id)
    new = read(">", block=block_ms)
    if new is not None:
        written += write_entry(redis, conn, *new)
    return written


def write_entry(redis: Redis, conn: psycopg.Connection, entry_id: bytes, fields: dict[bytes, bytes]) -> bool:
    """Write one entry and remove it from the stream, or leave it pending, or move it to the dead stream.

    Returns:
        Whether the entry was written.

    Raises:
        psycopg.OperationalError: the connection to Postgres was lost. The entry stays pending.
    """
    try:
        write_request(conn, decode(fields[FIELD]))
    except psycopg.OperationalError:
        raise
    except (psycopg.Error, ValueError, KeyError, TypeError) as error:
        (pending,) = redis.xpending_range(STREAM, GROUP, min=entry_id, max=entry_id, count=1)
        deliveries = int(pending["times_delivered"])
        if deliveries < MAX_DELIVERIES:
            logger.warning("stream entry %s: not written (%s), delivery %d", entry_id, type(error).__name__, deliveries)
            return False
        logger.error(
            "stream entry %s: not written in %d deliveries (%s), moved to %s",
            entry_id,
            deliveries,
            type(error).__name__,
            DEAD_STREAM,
        )
        try:
            with redis.pipeline(transaction=True) as pipe:
                pipe.xadd(DEAD_STREAM, {**fields, b"error": type(error).__name__, b"source_id": entry_id})
                pipe.xack(STREAM, GROUP, entry_id)
                pipe.xdel(STREAM, entry_id)
                pipe.execute()
        except OutOfMemoryError:
            # A full Redis refuses the XADD, and the transaction with it. The entry stays pending and the
            # pass goes on, so the entries behind it are written and free the memory it needs.
            logger.warning("stream entry %s: Redis full, left pending until there is room in %s", entry_id, DEAD_STREAM)
        return False
    with redis.pipeline(transaction=True) as pipe:
        pipe.xack(STREAM, GROUP, entry_id)
        pipe.xdel(STREAM, entry_id)
        pipe.execute()
    return True


def run(
    redis: Redis,
    connect: Callable[[], psycopg.Connection],
    *,
    stopping: threading.Event,
    block_ms: int = WAIT_MS,
    retry: float = RECONNECT_WAIT,
) -> None:
    """The writer: make the group, then make passes until `stopping` is set.

    `connect` opens an autocommit connection. A lost connection is closed and a new one opened after
    `retry` seconds. While Redis is down, the loop waits `retry` seconds between tries.
    """
    conn: psycopg.Connection | None = None
    grouped = False
    try:
        while not stopping.is_set():
            try:
                if not grouped:
                    ensure_group(redis)
                    grouped = True
                if conn is None:
                    conn = connect()
                consume(redis, conn, block_ms=block_ms)
            except psycopg.OperationalError as error:
                # The type only: a connection error's message can echo the connection string.
                logger.warning("writer: Postgres unavailable (%s); trying again in %s s", type(error).__name__, retry)
                if conn is not None:
                    conn.close()
                    conn = None
                stopping.wait(retry)
            except RedisError as error:
                logger.warning("writer: Redis unavailable (%s); trying again in %s s", type(error).__name__, retry)
                stopping.wait(retry)
    finally:
        if conn is not None:
            conn.close()


def main() -> int:
    """Run the writer until SIGTERM, and return the exit status."""
    configure_logging()
    try:
        settings = read_service_settings(os.environ)
    except ConfigurationError as error:
        logger.error("writer: %s", error)
        return 1
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stopping.set())

    connect = partial(connect_to, settings.database_url)

    run(Redis.from_url(settings.redis_url), connect, stopping=stopping)
    return 0


if __name__ == "__main__":
    sys.exit(main())
