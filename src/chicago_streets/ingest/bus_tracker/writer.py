"""The writer's commit: one polled request into Postgres, as one transaction.

The rules are in docs/design/0004-vehicle-positions.md. `PolledRequest` is the stream record: the
client's `RequestRecord` plus the keys the poller gives it. `write_request` inserts the request's log
row, its raw body (when a response came back) and its positions, in one transaction, so a failed write
leaves none of them. Every insert is `ON CONFLICT DO NOTHING` on a key taken from the request or the
observation, so writing a request again, from a redelivered stream entry or a replay, adds no rows. A
position already stored keeps the first request that saw it.
"""

import dataclasses
from dataclasses import dataclass
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle

# The positions table has a column for every Vehicle field (tests/test_migrations.py checks it).
VEHICLE_COLUMNS = tuple(field.name for field in dataclasses.fields(Vehicle))

INSERT_REQUEST = """
    INSERT INTO request_log (poll_id, request_number, call, params, http_status, error,
                             request_start_time, request_end_time)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""
INSERT_RAW = """
    INSERT INTO raw_body (poll_id, request_number, body) VALUES (%s, %s, %s)
    ON CONFLICT DO NOTHING
"""
INSERT_POSITION = sql.SQL("INSERT INTO positions ({columns}) VALUES ({values}) ON CONFLICT DO NOTHING").format(
    columns=sql.SQL(", ").join(map(sql.Identifier, (*VEHICLE_COLUMNS, "poll_id", "request_number"))),
    values=sql.SQL(", ").join(sql.Placeholder() * (len(VEHICLE_COLUMNS) + 2)),
)


@dataclass(frozen=True, kw_only=True)
class PolledRequest:
    """One request of a poll, as the poller hands it to the writer.

    `poll_id` names the poll, the scheduler's dispatch of one group of routes. `request_number` is the
    request's attempt number within the poll's call, from 1.
    """

    poll_id: UUID
    request_number: int
    record: RequestRecord[Vehicle]


def write_request(conn: psycopg.Connection, polled: PolledRequest) -> None:
    """Commit one request's log row, raw body and positions together, or none of them.

    The block commits only when no transaction is already open on `conn`, so the writer opens its
    connection with `autocommit=True`. Inside a caller's transaction it is a savepoint, and the
    caller's commit decides.

    Raises:
        psycopg.Error: the write failed and was rolled back.
    """
    key = (polled.poll_id, polled.request_number)
    record = polled.record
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
        cursor.executemany(
            INSERT_POSITION,
            [(*(getattr(vehicle, column) for column in VEHICLE_COLUMNS), *key) for vehicle in record.parsed],
        )
