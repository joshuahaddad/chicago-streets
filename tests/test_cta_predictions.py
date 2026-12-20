"""Tests for ingest.bus_tracker.cta_predictions: which buses a pass asks for, what it stores, and its budget."""

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta

import httpx
import psycopg
import pytest
from conftest import NO_DATA, polled, prediction, vehicle
from redis import Redis

from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.cta_predictions import (
    batches,
    in_service,
    main,
    make_pass,
    poll_id,
    run,
)
from chicago_streets.ingest.bus_tracker.poller import next_chicago_midnight, request_count_key
from chicago_streets.ingest.bus_tracker.retry import RetrySettings

KEY = "fake-key"  # Not a real key.
LIMIT = "Transaction limit for current day has been exceeded."
# 5 December 2026 is CST: a local `tmstmp` is 6 hours behind UTC.
NOW = datetime(2026, 12, 5, 18, 0, 0)  # Naive UTC, 12:00 in Chicago.


class Bus:
    """A fake Bus Tracker on a fake clock: each request takes `takes`; a bus in `running` has one prediction."""

    def __init__(self, *, now=NOW, takes=timedelta(seconds=1), running=(), limit=False):
        self.now = now
        self.takes = takes
        self.running = set(running)
        self.limit = limit
        self.asked = []

    def clock(self):
        return self.now

    def handler(self, request):
        vids = request.url.params["vid"].split(",")
        self.asked.append(vids)
        self.now += self.takes  # The response arrives after the request was sent.
        if self.limit:
            return httpx.Response(200, json={"bustime-response": {"error": [{"msg": LIMIT}]}})
        found = [prediction(vid=vid) for vid in vids if vid in self.running]
        missing = [{"vid": vid, "msg": NO_DATA} for vid in vids if vid not in self.running]
        response = {"prd": found} if found else {}
        if missing:
            response["error"] = missing
        return httpx.Response(200, content=json.dumps({"bustime-response": response}).encode())

    def api(self):
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return CTABusAPI(http=http, key=KEY, settings=RetrySettings(), now=self.clock, sleep=lambda seconds: None)


POSITION_POLL = uuid.UUID("00000000-0000-5000-8000-0000000000dd")


def store_positions(conninfo, *positions):
    """Positions as (vid, local time on 5 December 2026)."""
    vehicles = [vehicle(vid=vid, tmstmp=f"20261205 {t}") for vid, t in positions]
    with psycopg.connect(conninfo, autocommit=True) as conn:
        writer.write_request(conn, polled(*vehicles, poll_id=POSITION_POLL))


def one_pass(conninfo, redis, bus, **kwargs):
    with psycopg.connect(conninfo, autocommit=True) as conn:
        return make_pass(bus.api(), redis, conn, clock=bus.clock, **kwargs)


def logged(conninfo):
    with psycopg.connect(conninfo) as conn:
        return conn.execute(
            "SELECT r.poll_id, r.request_number, r.params->>'vid', r.error, b.body IS NOT NULL"
            " FROM request_log r LEFT JOIN raw_body b USING (poll_id, request_number)"
            " WHERE r.call = 'getpredictions' ORDER BY r.request_start_time"
        ).fetchall()


# Which buses a pass asks for


def test_buses_are_asked_for_sorted_in_batches_of_ten():
    found = batches([f"8{n:03}" for n in range(25, 0, -1)])

    assert [len(b) for b in found] == [10, 10, 5]
    assert found[0][:2] == ("8001", "8002")


def test_a_bus_is_in_service_if_it_reported_within_the_window(database):
    # NOW is 12:00:00 local; the window is the 2 minutes before it (IN_SERVICE).
    store_positions(database, ("8001", "11:58:30"), ("8001", "11:50:00"), ("8002", "11:50:00"), ("8003", "11:59:59"))

    with psycopg.connect(database) as conn:
        found = in_service(conn, now=NOW)

    assert found == ["8001", "8003"]


# What a pass stores


def test_a_pass_asks_for_every_bus_in_service_and_stores_each_request(database, redis):
    store_positions(database, *[(f"8{n:03}", "11:59:00") for n in range(1, 13)])
    bus = Bus(running=[f"8{n:03}" for n in range(1, 12)])  # 8012: No data found.

    result = one_pass(database, redis, bus)

    assert bus.asked == [[f"8{n:03}" for n in range(1, 11)], ["8011", "8012"]]
    assert (result.asked, result.calls, result.requests, result.predictions) == (12, 2, 2, 11)
    first, second = ("8001,8002,8003,8004,8005,8006,8007,8008,8009,8010", "8011,8012")
    assert logged(database) == [
        (poll_id(tuple(first.split(",")), dispatched_at=NOW), 1, first, None, True),
        (poll_id(("8011", "8012"), dispatched_at=NOW + timedelta(seconds=1)), 1, second, None, True),
    ]
    assert redis.get(request_count_key(NOW)) == b"2"


def test_predictions_are_kept_only_as_raw_bodies(database, redis):
    store_positions(database, ("8001", "11:59:00"))

    one_pass(database, redis, Bus(running=["8001"]))

    with psycopg.connect(database) as conn:
        (body,) = conn.execute("SELECT body FROM raw_body r JOIN request_log l USING (poll_id, request_number)"
                               " WHERE l.call = 'getpredictions'").fetchone()  # fmt: skip
    assert json.loads(body)["bustime-response"]["prd"][0]["vid"] == "8001"


def test_a_pass_with_no_bus_in_service_sends_nothing(database, redis):
    bus = Bus()

    result = one_pass(database, redis, bus)

    assert (result.asked, bus.asked) == (0, [])


# The budget


def test_the_pass_ends_once_the_days_count_reaches_the_ceiling(database, redis, caplog):
    store_positions(database, *[(f"8{n:03}", "11:59:00") for n in range(1, 31)])
    redis.set(request_count_key(NOW), 98)
    bus = Bus(running=[f"8{n:03}" for n in range(1, 31)])

    with caplog.at_level(logging.WARNING):
        result = one_pass(database, redis, bus, ceiling=100)

    assert (len(bus.asked), result.stopped_by) == (2, "ceiling")
    assert redis.get(request_count_key(NOW)) == b"100"
    assert "ceiling; ending the pass (100 requests today)" in caplog.text


def test_no_request_is_sent_when_the_count_cant_be_read(database):
    store_positions(database, ("8001", "11:59:00"))
    bus = Bus(running=["8001"])
    unreachable = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)

    result = one_pass(database, unreachable, bus)

    assert (bus.asked, result.stopped_by) == ([], "count unread")


def test_the_daily_limit_ends_the_pass_after_logging_its_request(database, redis, caplog):
    store_positions(database, *[(f"8{n:03}", "11:59:00") for n in range(1, 13)])
    bus = Bus(limit=True)

    with caplog.at_level(logging.ERROR):
        result = one_pass(database, redis, bus)

    assert (result.calls, result.stopped_by, len(bus.asked)) == (1, "DailyLimitExceeded", 1)
    assert [row[3] for row in logged(database)] == ["DailyLimitExceeded"]


# The loop


class Stopping(threading.Event):
    """A stop event that records each wait and sets itself after `waits` of them."""

    def __init__(self, waits):
        super().__init__()
        self.waits = waits
        self.waited = []

    def wait(self, timeout=None):
        self.waited.append(timeout)
        if len(self.waited) >= self.waits:
            self.set()
        return self.is_set()


def test_passes_start_every_interval_from_the_last_start(database, redis):
    store_positions(database, ("8001", "11:59:00"))
    bus = Bus(running=["8001"], takes=timedelta(seconds=10))
    stopping = Stopping(waits=1)

    def connect():
        return psycopg.connect(database, autocommit=True)

    run(bus.api(), redis, connect, stopping=stopping, clock=bus.clock, every=timedelta(minutes=3))

    assert stopping.waited == [170.0]  # The pass took one 10 s request.


def test_after_the_daily_limit_the_loop_waits_for_midnight_in_chicago(database, redis):
    store_positions(database, ("8001", "11:59:00"))
    bus = Bus(limit=True, takes=timedelta(0))
    stopping = Stopping(waits=1)

    def connect():
        return psycopg.connect(database, autocommit=True)

    run(bus.api(), redis, connect, stopping=stopping, clock=bus.clock)

    assert stopping.waited == [(next_chicago_midnight(NOW) - NOW).total_seconds()]


def test_a_pass_that_fails_on_postgres_is_logged_by_type_only(redis, caplog):
    bus = Bus()
    stopping = Stopping(waits=2)

    def connect():
        raise psycopg.OperationalError("connection refused")

    with caplog.at_level(logging.WARNING):
        run(bus.api(), redis, connect, stopping=stopping, clock=bus.clock, every=timedelta(0))

    assert caplog.text.count("Postgres failed (OperationalError)") == 2
    assert "connection refused" not in caplog.text


def test_main_names_a_missing_setting_and_exits_one(monkeypatch, caplog):
    for variable in ("DATABASE_URL", "REDIS_URL", "CTA_BUS_TRACKER_KEY_FILE"):
        monkeypatch.delenv(variable, raising=False)

    with caplog.at_level(logging.ERROR):
        assert main() == 1
    assert "DATABASE_URL: not set" in caplog.text


@pytest.mark.parametrize("vids", [[], ["8001"]])
def test_poll_ids_differ_by_vehicles_and_time(vids):
    first = poll_id(tuple(vids), dispatched_at=NOW)

    assert first == poll_id(tuple(vids), dispatched_at=NOW)
    assert first != poll_id((*vids, "8002"), dispatched_at=NOW)
    assert first != poll_id(tuple(vids), dispatched_at=NOW + timedelta(microseconds=1))
