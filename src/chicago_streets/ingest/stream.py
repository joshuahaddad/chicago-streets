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

`encode` writes a request as JSON: the body as base64, times and dates as ISO strings. `decode`
reads it back. The Redis client must not decode responses: entries are read as bytes.
"""

import base64
import dataclasses
import json
import logging
from datetime import date, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from redis import Redis, ResponseError

from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle
from chicago_streets.ingest.writer import PolledRequest, write_request

logger = logging.getLogger(__name__)

STREAM = "positions"
DEAD_STREAM = "positions-dead"
GROUP = "writers"
# One writer (note 0004), under a fixed name: a restarted writer reads its own pending entries.
CONSUMER = "writer"
FIELD = b"polled"
MAX_DELIVERIES = 5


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
            "request_start_time": record.request_start_time,
            "request_end_time": record.request_end_time,
            "parsed": [dataclasses.asdict(vehicle) for vehicle in record.parsed],
        },
        default=lambda value: value.isoformat(),  # The datetimes, and a vehicle's service date.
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
            parsed=tuple(vehicle_from_json(vehicle) for vehicle in entry["parsed"]),
        ),
    )


def vehicle_from_json(fields: dict[str, Any]) -> Vehicle:
    """A vehicle from `encode`'s JSON: its fields as written, with the times and service date read from ISO."""
    srvtmstmp, stsd = fields["srvtmstmp"], fields["stsd"]
    return Vehicle(
        **fields
        | {
            "tmstmp": datetime.fromisoformat(fields["tmstmp"]),
            "srvtmstmp": None if srvtmstmp is None else datetime.fromisoformat(srvtmstmp),
            "stsd": None if stsd is None else date.fromisoformat(stsd),
        }
    )


def add(redis: Redis, polled: PolledRequest) -> None:
    """Append one polled request to the stream."""
    redis.xadd(STREAM, {FIELD: encode(polled)})


def ensure_group(redis: Redis) -> None:
    """Create the writers' group, and the stream if it doesn't exist. A group that exists is left as it is."""
    try:
        redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as error:
        if not str(error).startswith("BUSYGROUP"):
            raise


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
        with redis.pipeline(transaction=True) as pipe:
            pipe.xadd(DEAD_STREAM, {**fields, b"error": type(error).__name__, b"source_id": entry_id})
            pipe.xack(STREAM, GROUP, entry_id)
            pipe.xdel(STREAM, entry_id)
            pipe.execute()
        return False
    with redis.pipeline(transaction=True) as pipe:
        pipe.xack(STREAM, GROUP, entry_id)
        pipe.xdel(STREAM, entry_id)
        pipe.execute()
    return True
