"""Tests for ingest.bus_tracker.stream: the poller's requests through a Redis Stream to the writer's commit."""

import dataclasses
import threading
import time

import psycopg
import pytest
from conftest import EVERY_FIELD, busy_request, fill, polled, vehicle
from redis import Redis, ResponseError

from chicago_streets.ingest.bus_tracker.stream import (
    CONSUMER,
    DEAD_STREAM,
    FIELD,
    GROUP,
    MAX_DELIVERIES,
    STREAM,
    add,
    consume,
    decode,
    encode,
    ensure_group,
    main,
    run,
    write_entry,
)
from chicago_streets.ingest.bus_tracker.writer import write_request

BLOCK_MS = 10  # A pass waits this long for a new entry; the tests add theirs before the pass.


@pytest.fixture
def conn(database):
    """A connection as the writer opens it: autocommit, so each request's transaction commits itself."""
    with psycopg.connect(database, autocommit=True) as conn:
        yield conn


def stream_state(redis):
    return {
        "stream": redis.xlen(STREAM),
        "pending": redis.xpending(STREAM, GROUP)["pending"],
        "dead": redis.xlen(DEAD_STREAM),
    }


def positions(conn):
    return [vid for (vid,) in conn.execute("SELECT vid FROM positions ORDER BY vid")]


def test_a_request_survives_the_stream_encoding_unchanged():
    request = polled(vehicle(**EVERY_FIELD))
    (parsed,) = request.record.parsed
    assert [f.name for f in dataclasses.fields(parsed) if getattr(parsed, f.name) is None] == []

    assert decode(encode(request)) == request


def test_a_request_with_no_body_survives_the_stream_encoding_unchanged():
    timed_out = polled()
    request = dataclasses.replace(
        timed_out, record=dataclasses.replace(timed_out.record, raw=None, http_status=None, error="Transient")
    )

    assert decode(encode(request)) == request


def test_an_added_request_is_written_and_leaves_the_stream(redis, conn):
    ensure_group(redis)
    add(redis, polled(vehicle(vid="8123"), vehicle(vid="8124")))

    written = consume(redis, conn, block_ms=BLOCK_MS)

    assert written == 1
    assert positions(conn) == ["8123", "8124"]
    assert stream_state(redis) == {"stream": 0, "pending": 0, "dead": 0}


def test_a_group_made_twice_is_made_once(redis):
    ensure_group(redis)
    ensure_group(redis)

    assert [g["name"] for g in redis.xinfo_groups(STREAM)] == [GROUP.encode()]


def test_an_entry_committed_but_not_acked_is_written_again_adding_nothing(redis, conn):
    # A writer that died between its commit and its XACK: the entry is still pending on restart.
    ensure_group(redis)
    request = polled(vehicle(vid="8123"))
    add(redis, request)
    redis.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=1)
    write_request(conn, request)

    written = consume(redis, conn, block_ms=BLOCK_MS)

    assert written == 1
    assert positions(conn) == ["8123"]
    assert conn.execute("SELECT count(*) FROM request_log").fetchone() == (1,)
    assert stream_state(redis) == {"stream": 0, "pending": 0, "dead": 0}


@pytest.mark.parametrize(
    ("poison", "error"),
    [
        # Postgres refuses a NUL byte in text, on every attempt.
        (lambda redis: add(redis, polled(vehicle(vid="8123", rt="2\x002"))), "DataError"),
        (lambda redis: redis.xadd(STREAM, {FIELD: b"not json"}), "JSONDecodeError"),
    ],
)
def test_an_entry_that_never_writes_is_set_aside_and_the_rest_go_on(redis, conn, poison, error):
    ensure_group(redis)
    poison(redis)
    add(redis, polled(vehicle(vid="9999")))

    passes = [consume(redis, conn, block_ms=BLOCK_MS) for _ in range(MAX_DELIVERIES)]

    assert passes == [0, 1, 0, 0, 0]  # The poison entry is delivered once per pass; the good one lands on pass 2.
    assert positions(conn) == ["9999"]
    assert stream_state(redis) == {"stream": 0, "pending": 0, "dead": 1}
    ((_, dead),) = redis.xrange(DEAD_STREAM)
    assert dead[b"error"] == error.encode()


def test_an_entry_failing_fewer_times_than_the_limit_stays_pending(redis, conn):
    ensure_group(redis)
    add(redis, polled(vehicle(vid="8123", rt="2\x002")))

    for _ in range(MAX_DELIVERIES - 1):
        consume(redis, conn, block_ms=BLOCK_MS)

    assert stream_state(redis) == {"stream": 1, "pending": 1, "dead": 0}


def test_with_postgres_down_a_pass_reads_nothing(redis, database):
    ensure_group(redis)
    add(redis, polled(vehicle(vid="8123")))
    down = psycopg.connect(database, autocommit=True)
    down.close()

    with pytest.raises(psycopg.OperationalError):
        consume(redis, down, block_ms=BLOCK_MS)

    assert stream_state(redis) == {"stream": 1, "pending": 0, "dead": 0}


def test_a_connection_lost_mid_write_leaves_the_entry_pending_and_not_set_aside(redis, database):
    ensure_group(redis)
    add(redis, polled(vehicle(vid="8123")))
    ((_, ((entry_id, fields),)),) = redis.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=1)
    lost = psycopg.connect(database, autocommit=True)
    lost.close()

    with pytest.raises(psycopg.OperationalError):
        write_entry(redis, lost, entry_id, fields)

    assert stream_state(redis) == {"stream": 1, "pending": 1, "dead": 0}


def test_a_redis_error_other_than_an_existing_group_is_raised(redis):
    redis.set(STREAM, "not a stream")

    with pytest.raises(ResponseError, match="WRONGTYPE"):
        ensure_group(redis)


# The writer process


def until(condition, timeout=5.0):
    """Wait up to `timeout` seconds for `condition()` to hold."""
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def writing(redis, connect, *, retry=0.01):
    """The writer loop in a thread; returns its stop event and thread."""
    stopping = threading.Event()
    thread = threading.Thread(target=run, args=(redis, connect), kwargs={"stopping": stopping, "retry": retry})
    thread.start()
    return stopping, thread


def test_the_writer_writes_what_the_stream_holds_until_stopped(redis, database, conn):
    add(redis, polled(vehicle(vid="8123")))
    stopping, thread = writing(redis, lambda: psycopg.connect(database, autocommit=True))

    until(lambda: positions(conn) == ["8123"])
    stopping.set()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert stream_state(redis) == {"stream": 0, "pending": 0, "dead": 0}


def test_the_writer_connects_again_after_postgres_fails(redis, database, conn):
    add(redis, polled(vehicle(vid="8123")))
    attempts = []

    def connect():
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg.OperationalError("connection refused")
        return psycopg.connect(database, autocommit=True)

    stopping, thread = writing(redis, connect)
    until(lambda: positions(conn) == ["8123"])
    stopping.set()
    thread.join(timeout=5)

    assert len(attempts) == 2


def test_a_writer_started_on_a_full_redis_drains_it_and_redis_takes_entries_again(redis, database, conn):
    ensure_group(redis)
    fill(redis, lambda: add(redis, busy_request()))

    stopping, thread = writing(redis, lambda: psycopg.connect(database, autocommit=True))
    until(lambda: redis.xlen(STREAM) == 0)  # A full Redis refuses XGROUP CREATE, even for a group that exists.
    stopping.set()
    thread.join(timeout=5)
    add(redis, busy_request())

    assert len(positions(conn)) == 100
    assert redis.xlen(STREAM) == 1


def test_a_full_redis_leaves_an_entry_due_to_be_set_aside_pending_and_the_rest_go_on(redis, database, conn, caplog):
    ensure_group(redis)
    add(redis, polled(vehicle(vid="9999", rt="2\x002")))  # Postgres refuses it on every delivery.
    for _ in range(MAX_DELIVERIES - 1):
        consume(redis, conn, block_ms=BLOCK_MS)
    fill(redis, lambda: add(redis, busy_request()))

    stopping, thread = writing(redis, lambda: psycopg.connect(database, autocommit=True))
    until(lambda: stream_state(redis) == {"stream": 0, "pending": 0, "dead": 1})
    stopping.set()
    thread.join(timeout=5)

    assert len(positions(conn)) == 100
    assert "Redis full, left pending" in caplog.text  # Set aside on a later pass, once entries behind it freed room.


def test_the_writer_waits_while_redis_is_down():
    down = Redis(host="localhost", port=1, socket_connect_timeout=0.1)
    stopping, thread = writing(down, no_database)

    stopping.set()
    thread.join(timeout=5)

    assert not thread.is_alive()


def no_database():
    raise psycopg.OperationalError("connection refused")


def test_main_names_a_missing_setting_and_exits_one(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.delenv("REDIS_URL", raising=False)

    assert main() == 1
    assert "REDIS_URL: not set" in caplog.text
