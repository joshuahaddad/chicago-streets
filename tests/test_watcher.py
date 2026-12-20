"""Tests for ingest.bus_tracker.watcher: which pids each pass fetches, and what a pass stores (note 0006)."""

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta

import httpx
import psycopg
import pytest
from conftest import NO_DATA, polled, vehicle

from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.poller import request_count_key
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.bus_tracker.watcher import (
    NEW_PID_LOOKBACK,
    SWEEP_EVERY,
    batches,
    main,
    poll_id,
    run,
    unknown_pids,
    watch,
)

KEY = "fake-key"  # Not a real key.
LIMIT = "Transaction limit for current day has been exceeded."
# 5 December 2026 is CST: a local `tmstmp` is 6 hours behind UTC.
NOW = datetime(2026, 12, 5, 18, 0, 0)  # Naive UTC.


def made_up_pattern(pid, *, pdist=720.0):
    """A made-up pattern in CTA's shape, invented stops (tests/fixtures/bus_tracker)."""
    return {
        "pid": pid,
        "ln": 1500.0,
        "rtdir": "Eastbound",
        "pt": [
            {"seq": 1, "lat": 41.9, "lon": -87.7, "typ": "S", "stpid": "9101", "stpnm": "Example & First",
             "pdist": 0.0},
            {"seq": 2, "lat": 41.9, "lon": -87.699, "typ": "W", "pdist": 0.0},
            {"seq": 3, "lat": 41.9001, "lon": -87.697, "typ": "S", "stpid": "9102", "stpnm": "Example & Second",
             "pdist": pdist},
        ],
    }  # fmt: skip


class Bus:
    """A fake Bus Tracker on a fake clock: each request takes `takes`, and answers what `patterns` holds."""

    def __init__(self, *, now=NOW, takes=timedelta(seconds=3), patterns=None, limit=False):
        self.now = now
        self.takes = takes
        self.patterns = patterns if patterns is not None else {}
        self.limit = limit
        self.asked = []

    def clock(self):
        return self.now

    def handler(self, request):
        pids = request.url.params["pid"].split(",")
        self.asked.append(pids)
        self.now += self.takes  # The response arrives after the request was sent.
        if self.limit:
            return httpx.Response(200, json={"bustime-response": {"error": [{"msg": LIMIT}]}})
        found = [made_up_pattern(int(pid), pdist=self.patterns[pid]) for pid in pids if pid in self.patterns]
        missing = [{"pid": pid, "msg": NO_DATA} for pid in pids if pid not in self.patterns]
        response = {"ptr": found} if found else {}
        if missing:
            response["error"] = missing
        return httpx.Response(200, content=json.dumps({"bustime-response": response}).encode())

    def api(self):
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return CTABusAPI(http=http, key=KEY, settings=RetrySettings(), now=self.clock, sleep=lambda seconds: None)


POSITION_POLL = uuid.UUID("00000000-0000-5000-8000-0000000000cc")


def store_positions(conninfo, *positions):
    """Positions as (pid, local time on 5 December 2026), each from its own bus."""
    vehicles = [vehicle(vid=f"8{n:03}", tmstmp=f"20261205 {t}", pid=pid) for n, (pid, t) in enumerate(positions)]
    with psycopg.connect(conninfo, autocommit=True) as conn:
        writer.write_request(conn, polled(*vehicles, poll_id=POSITION_POLL))


def utc(local):
    """A local time on 5 December 2026 as naive UTC."""
    return datetime.fromisoformat(f"2026-12-05 {local}") + timedelta(hours=6)


def versions(conninfo):
    with psycopg.connect(conninfo) as conn:
        return conn.execute(
            "SELECT pid, first_seen, last_seen FROM pattern_version ORDER BY pid, first_seen"
        ).fetchall()


def make_pass(conninfo, redis, bus, *, sweep):
    with psycopg.connect(conninfo, autocommit=True) as conn:
        return watch(bus.api(), redis, conn, sweep=sweep, clock=bus.clock)


# Which pids a pass fetches


def test_pids_are_fetched_sorted_in_batches_of_ten():
    found = batches([*range(9025, 9000, -1), 9001])

    assert [len(b) for b in found] == [10, 10, 5]
    assert found[0][:2] == ("9001", "9002")


def test_unknown_pids_come_with_their_earliest_position_from_all_of_positions(database):
    # 9001 was first seen in the morning and again within the lookback; 9002 only in the morning.
    store_positions(database, (9001, "06:00:00"), (9001, "11:30:00"), (9002, "06:00:00"))

    with psycopg.connect(database) as conn:
        everything = unknown_pids(conn, since=None)
        recent = unknown_pids(conn, since=NOW - NEW_PID_LOOKBACK)
        nothing = unknown_pids(conn, since=NOW)

    assert everything == {9001: utc("06:00:00"), 9002: utc("06:00:00")}
    assert recent == {9001: utc("06:00:00")}
    assert nothing == {}


def test_a_new_pid_pass_fetches_only_recent_pids_with_no_version(database, redis):
    store_positions(database, (9001, "11:30:00"), (9002, "06:00:00"))
    bus = Bus(patterns={"9001": 720.0, "9002": 720.0})

    result = make_pass(database, redis, bus, sweep=False)
    again = make_pass(database, redis, bus, sweep=False)

    assert bus.asked == [["9001"]]
    assert (result.asked, again.asked) == (1, 0)


def test_a_sweep_fetches_every_stored_pid_and_every_pid_with_no_version(database, redis):
    store_positions(database, (9001, "11:30:00"), (9002, "06:00:00"))
    bus = Bus(patterns={"9001": 720.0, "9002": 720.0, "9003": 720.0})
    make_pass(database, redis, bus, sweep=False)  # 9001 is stored.

    result = make_pass(database, redis, bus, sweep=True)

    assert bus.asked[-1] == ["9001", "9002"]
    assert result.outcomes == {"first": 1, "seen": 1}


# What a pass stores


def test_a_sweep_backfills_every_pid_backdated_to_its_first_position(database, redis):
    store_positions(database, *[(9000 + n, f"0{n % 10}:00:00") for n in range(1, 13)])
    bus = Bus(patterns={str(9000 + n): 720.0 for n in range(1, 13)})

    result = make_pass(database, redis, bus, sweep=True)  # Two calls, sent at NOW and NOW + 3 s.

    assert (result.asked, result.calls, result.requests) == (12, 2, 2)
    assert versions(database) == [
        (9000 + n, utc(f"0{n % 10}:00:00"), NOW + timedelta(seconds=3 * (n > 10))) for n in range(1, 13)
    ]
    with psycopg.connect(database) as conn:
        unversioned = conn.execute("SELECT count(*) FROM position_version WHERE version_first_seen IS NULL").fetchone()
    assert unversioned == (0,)


def test_the_fetch_time_is_taken_before_the_request(database, redis):
    store_positions(database, (9001, "11:30:00"))
    bus = Bus(patterns={"9001": 720.0}, takes=timedelta(seconds=20))
    make_pass(database, redis, bus, sweep=True)  # Sent at NOW, answered at NOW + 20 s.
    bus.patterns["9001"] = 800.0  # The stop moves.

    make_pass(database, redis, bus, sweep=True)  # Sent at NOW + 20 s.

    changed_at = NOW + timedelta(seconds=20)
    assert versions(database) == [(9001, utc("11:30:00"), NOW), (9001, changed_at, changed_at)]


def test_a_repeated_sweep_with_the_same_content_only_moves_last_seen(database, redis):
    store_positions(database, (9001, "11:30:00"))
    bus = Bus(patterns={"9001": 720.0})

    make_pass(database, redis, bus, sweep=True)
    make_pass(database, redis, bus, sweep=True)

    assert versions(database) == [(9001, utc("11:30:00"), NOW + timedelta(seconds=3))]


def test_every_request_is_logged_under_its_fetch_and_counted_for_the_day(database, redis):
    store_positions(database, (9001, "11:30:00"), (9002, "11:30:00"))
    bus = Bus(patterns={"9001": 720.0})  # 9002: No data found.

    result = make_pass(database, redis, bus, sweep=True)

    assert (result.empty, result.failed) == (("9002",), ())
    with psycopg.connect(database) as conn:
        logged = conn.execute(
            "SELECT poll_id, request_number, call, params->>'pid' FROM request_log WHERE call = 'getpatterns'"
        ).fetchall()
        bodies = conn.execute("SELECT count(*) FROM raw_body WHERE poll_id = %s", (logged[0][0],)).fetchone()
    assert logged == [(poll_id(("9001", "9002"), dispatched_at=NOW), 1, "getpatterns", "9001,9002")]
    assert bodies == (1,)
    assert redis.get(request_count_key(NOW)) == b"1"


def test_the_daily_limit_ends_the_pass_after_logging_its_request(database, redis, caplog):
    store_positions(database, *[(9000 + n, "11:30:00") for n in range(1, 13)])
    bus = Bus(limit=True)

    with caplog.at_level(logging.ERROR):
        result = make_pass(database, redis, bus, sweep=True)

    assert (result.calls, result.stopped_by, len(bus.asked)) == (1, "DailyLimitExceeded", 1)
    assert "DailyLimitExceeded; ending the pass" in caplog.text
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT error FROM request_log WHERE call = 'getpatterns'").fetchall() == [
            ("DailyLimitExceeded",)
        ]
    assert versions(database) == []


# The loop


def test_the_loop_sweeps_at_start_then_fetches_new_pids_until_a_sweep_is_due(database, redis):
    store_positions(database, (9001, "11:30:00"))
    bus = Bus(patterns={"9001": 720.0, "9002": 720.0})
    stopping = threading.Event()
    kinds = []

    def connect():
        if len(kinds) == 3:
            stopping.set()
        bus.now += SWEEP_EVERY / 2  # Each pass starts half a sweep interval after the last.
        kinds.append(len(bus.asked))
        return psycopg.connect(database, autocommit=True)

    run(bus.api(), redis, connect, stopping=stopping, clock=bus.clock, every=timedelta(0))

    # Pass 1 sweeps (9001); pass 2 has no new pid; pass 3 is due to sweep again; pass 4 is stopped.
    assert bus.asked == [["9001"], ["9001"]]


def test_a_pass_that_fails_on_postgres_is_logged_and_the_sweep_stays_due(redis, caplog):
    bus = Bus()
    stopping = threading.Event()
    tries = []

    def connect():
        tries.append(bus.clock())
        if len(tries) == 2:
            stopping.set()
        raise psycopg.OperationalError("connection refused")

    with caplog.at_level(logging.WARNING):
        run(bus.api(), redis, connect, stopping=stopping, clock=bus.clock, every=timedelta(0))

    assert len(tries) == 2
    assert caplog.text.count("Postgres failed (OperationalError)") == 2
    assert "connection refused" not in caplog.text


def test_main_names_a_missing_setting_and_exits_one(monkeypatch, caplog):
    for variable in ("DATABASE_URL", "REDIS_URL", "CTA_BUS_TRACKER_KEY_FILE"):
        monkeypatch.delenv(variable, raising=False)

    with caplog.at_level(logging.ERROR):
        assert main() == 1
    assert "DATABASE_URL: not set" in caplog.text


@pytest.mark.parametrize("sweep", [True, False])
def test_a_pass_with_nothing_to_fetch_sends_nothing(database, redis, sweep):
    bus = Bus()

    result = make_pass(database, redis, bus, sweep=sweep)

    assert (result.asked, bus.asked) == (0, [])
