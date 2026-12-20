"""Tests for ingest.bus_tracker.poller: when a group is polled next, and what one poll hands on (note 0004)."""

import logging
import os
import queue
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx
import psycopg
import pytest
from conftest import NO_DATA, POLLED_AT, body, busy_request, fill, gtfs_zip, polled, vehicle
from redis import ConnectionError as RedisConnectionError
from redis import Redis

from chicago_streets.ingest.bus_tracker import poller
from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.poller import (
    BLOCKED_UNTIL,
    BUFFER_SIZE,
    KEY_REJECTED,
    LAST_REQUEST,
    MIN_GAP,
    NO_SCHEDULE_WAIT,
    SEND_RETRY,
    Stopped,
    drain,
    groups,
    load_groups,
    main,
    next_request,
    poll,
    poll_id,
    rejected_at,
    remember_rejection,
    request_count_key,
    run,
    send,
    send_one,
    start_times,
)
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.bus_tracker.stream import STREAM, add
from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.ingest.gtfs.schedule import RouteTrips
from chicago_streets.ingest.utils import utc_now

KEY = "fake-key"  # Not a real key: low entropy, so gitleaks rightly ignores it.
LIMIT = "Transaction limit for current day has been exceeded."

# POLLED_AT is 14:16:00 UTC on Friday 20 November 2026, 08:16 in Chicago.
DISPATCHED_AT = POLLED_AT


def api(*responses):
    """A client whose requests get `responses` in order, and never wait between attempts."""
    answers = iter(responses)
    http = httpx.Client(transport=httpx.MockTransport(lambda request: next(answers)))
    return CTABusAPI(http=http, key=KEY, settings=RetrySettings(), sleep=lambda seconds: None)


def answer(*vehicles, errors=()):
    return httpx.Response(200, content=body(*vehicles, errors=errors))


def no_database():
    raise psycopg.OperationalError("connection refused")


def take_all(buffer):
    items = []
    while not buffer.empty():
        items.append(buffer.get_nowait())
    return items


# When a group is polled next


def test_the_next_request_waits_min_gap_after_the_last():
    newest_report = DISPATCHED_AT - timedelta(minutes=5)  # A stopped route: its newest report is old.

    assert next_request(last_request=DISPATCHED_AT, newest_report=newest_report) == DISPATCHED_AT + MIN_GAP


def test_the_next_request_waits_for_the_next_report_when_that_is_later():
    newest_report = DISPATCHED_AT + timedelta(seconds=5)  # A bus reported just after the dispatch.

    assert next_request(last_request=DISPATCHED_AT, newest_report=newest_report) == newest_report + timedelta(
        seconds=30
    )


# Groups and the poll's ID


def test_groups_are_up_to_ten_routes_busiest_first():
    routes = [RouteTrips(route_id=str(n), trips=100 - n) for n in range(23)]

    assert groups(routes) == [
        tuple(str(n) for n in range(10)),
        tuple(str(n) for n in range(10, 20)),
        ("20", "21", "22"),
    ]


def test_a_poll_id_is_the_same_for_the_same_group_and_dispatch_and_differs_otherwise():
    first = poll_id(("22", "36"), dispatched_at=DISPATCHED_AT)

    assert poll_id(("22", "36"), dispatched_at=DISPATCHED_AT) == first
    assert poll_id(("22", "8"), dispatched_at=DISPATCHED_AT) != first
    assert poll_id(("22", "36"), dispatched_at=DISPATCHED_AT + timedelta(microseconds=1)) != first


# One poll


def test_a_poll_hands_on_every_request_numbered_under_one_poll_id(redis):
    buffer = queue.Queue()
    client = api(
        httpx.Response(503),
        answer(vehicle(vid="1", rt="22", tmstmp="20261120 08:15:50")),
    )

    poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    handed_on = take_all(buffer)
    assert [(p.poll_id, p.request_number) for p in handed_on] == [
        (poll_id(("22",), dispatched_at=DISPATCHED_AT), 1),
        (poll_id(("22",), dispatched_at=DISPATCHED_AT), 2),
    ]
    assert [[v.vid for v in p.record.parsed] for p in handed_on] == [[], ["1"]]


def test_a_poll_records_its_dispatch_and_counts_every_request(redis):
    client = api(httpx.Response(503), answer(vehicle(vid="1", rt="22")))

    poll(client, redis, queue.Queue(), ("22", "36"), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert redis.hget(LAST_REQUEST, "22,36") == DISPATCHED_AT.isoformat().encode()
    assert redis.get(request_count_key(DISPATCHED_AT)) == b"2"
    assert 0 < redis.ttl(request_count_key(DISPATCHED_AT)) <= timedelta(days=2).total_seconds()


def test_the_daily_count_is_by_the_day_in_chicago():
    # 23:30 on 20 November in Chicago is 05:30 UTC on the 21st.
    assert request_count_key(datetime(2026, 11, 21, 5, 30)) == "bus_tracker:requests:2026-11-20"


def test_a_poll_with_vehicles_is_next_due_by_its_newest_report(redis):
    # 08:16:10 in Chicago is 14:16:10 UTC, ten seconds after the dispatch.
    client = api(
        answer(vehicle(vid="1", rt="22", tmstmp="20261120 08:15:20"), vehicle(vid="2", tmstmp="20261120 08:16:10"))
    )

    outcome = poll(client, redis, queue.Queue(), ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert outcome.next_at == datetime(2026, 11, 20, 14, 16, 40)
    assert (outcome.blocked_until, outcome.stop) == (None, False)


def test_an_empty_group_waits_for_its_next_departure(redis, database, tmp_path):
    with psycopg.connect(database, autocommit=True) as conn:
        load_feed(conn, gtfs_zip(tmp_path / "a.zip"), published_at=None, fetched_at=datetime(2026, 11, 11))
    client = api(answer(errors=[{"msg": NO_DATA, "rt": "22"}]))

    outcome = poll(
        client,
        redis,
        queue.Queue(),
        ("22",),
        dispatched_at=DISPATCHED_AT,
        connect=lambda: psycopg.connect(database, autocommit=True),
    )

    # Route 22's next trip after 08:16 on Friday starts at 25:20, 01:20 on Saturday in Chicago, 07:20 UTC.
    assert outcome.next_at == datetime(2026, 11, 21, 7, 20)


def test_an_empty_group_with_no_schedule_waits_an_hour(redis, database):
    client = api(answer(errors=[{"msg": NO_DATA, "rt": "22"}]))

    outcome = poll(
        client,
        redis,
        queue.Queue(),
        ("22",),
        dispatched_at=DISPATCHED_AT,
        connect=lambda: psycopg.connect(database, autocommit=True),
    )

    assert outcome.next_at == DISPATCHED_AT + NO_SCHEDULE_WAIT


def test_an_empty_group_waits_min_gap_when_postgres_is_down(redis):
    client = api(answer(errors=[{"msg": NO_DATA, "rt": "22"}]))

    outcome = poll(client, redis, queue.Queue(), ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert outcome.next_at == DISPATCHED_AT + MIN_GAP


def test_a_failed_poll_hands_on_its_requests_and_tries_again_after_min_gap(redis):
    buffer = queue.Queue()
    client = api(*[httpx.Response(503)] * 4)

    outcome = poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert [p.record.http_status for p in take_all(buffer)] == [503] * 4
    assert outcome.next_at == DISPATCHED_AT + MIN_GAP


def test_the_daily_limit_blocks_polling_until_midnight_in_chicago(redis):
    buffer = queue.Queue()
    client = api(answer(errors=[{"msg": LIMIT}]))

    outcome = poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    midnight = datetime(2026, 11, 21, 6)  # Midnight in Chicago, in CST.
    assert outcome.blocked_until == midnight
    assert redis.get(BLOCKED_UNTIL) == midnight.isoformat().encode()
    assert [p.record.error for p in take_all(buffer)] == ["DailyLimitExceeded"]


def test_a_rejected_key_stops_the_poller_after_handing_on_its_request(redis):
    buffer = queue.Queue()
    client = api(answer(errors=[{"msg": "Invalid API access key supplied"}]))

    outcome = poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert outcome.stop
    assert [p.record.error for p in take_all(buffer)] == ["KeyRejected"]


def test_a_poll_goes_on_when_redis_is_down():
    down = Redis(host="localhost", port=1, socket_connect_timeout=0.1)
    buffer = queue.Queue()
    client = api(answer(vehicle(vid="1", rt="22")))

    poll(client, down, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert [[v.vid for v in p.record.parsed] for p in take_all(buffer)] == [["1"]]


# Start-up


def test_a_group_is_due_min_gap_after_its_last_request_and_at_once_with_none(redis):
    redis.hset(LAST_REQUEST, "22", DISPATCHED_AT.isoformat())

    due, blocked_until = start_times(redis, [("22",), ("36",)], now=DISPATCHED_AT + timedelta(seconds=10))

    assert due == {("22",): DISPATCHED_AT + MIN_GAP, ("36",): DISPATCHED_AT + timedelta(seconds=10)}
    assert blocked_until is None


def test_a_block_still_running_at_start_is_kept_and_a_past_one_ignored(redis):
    redis.set(BLOCKED_UNTIL, (DISPATCHED_AT + timedelta(hours=1)).isoformat())
    assert start_times(redis, [("22",)], now=DISPATCHED_AT)[1] == DISPATCHED_AT + timedelta(hours=1)

    redis.set(BLOCKED_UNTIL, (DISPATCHED_AT - timedelta(hours=1)).isoformat())
    assert start_times(redis, [("22",)], now=DISPATCHED_AT)[1] is None


def test_every_group_waits_min_gap_when_redis_is_down_at_start():
    down = Redis(host="localhost", port=1, socket_connect_timeout=0.1)

    due, blocked_until = start_times(down, [("22",), ("36",)], now=DISPATCHED_AT)

    assert due == {("22",): DISPATCHED_AT + MIN_GAP, ("36",): DISPATCHED_AT + MIN_GAP}
    assert blocked_until is None


def test_the_groups_are_read_again_until_postgres_answers(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as conn:
        load_feed(conn, gtfs_zip(tmp_path / "a.zip"), published_at=None, fetched_at=datetime(2026, 11, 11))
    attempts = []

    def connect():
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg.OperationalError("connection refused")
        return psycopg.connect(database, autocommit=True)

    found = load_groups(connect, stopping=threading.Event(), clock=lambda: DISPATCHED_AT, retry=0.01)

    assert (found, len(attempts)) == ([("22",)], 2)


def test_reading_the_groups_ends_empty_when_the_poller_is_stopped():
    stopping = threading.Event()
    stopping.set()

    assert load_groups(no_database, stopping=stopping, clock=lambda: DISPATCHED_AT, retry=0.01) == []


# Sending to the stream


class FlakyRedis:
    """A Redis whose first `failures` XADDs fail as if it were down."""

    def __init__(self, redis, failures):
        self.redis = redis
        self.failures = failures

    def xadd(self, *args, **kwargs):
        if self.failures:
            self.failures -= 1
            raise RedisConnectionError("down")
        return self.redis.xadd(*args, **kwargs)


def test_a_request_is_sent_again_until_redis_takes_it(redis):
    waits = []

    send_one(FlakyRedis(redis, failures=2), polled(vehicle()), sleep=waits.append)

    assert (redis.xlen(STREAM), waits) == (1, [SEND_RETRY, SEND_RETRY])


def test_draining_gives_up_after_its_wait_when_nothing_sends():
    buffer = queue.Queue()
    buffer.put(polled(vehicle()))

    assert not drain(buffer, timeout=0.05)


def test_draining_ends_once_the_sender_has_sent_everything(redis):
    buffer = queue.Queue()
    threading.Thread(target=send, args=(redis, buffer), daemon=True).start()
    buffer.put(polled(vehicle()))

    assert drain(buffer, timeout=5)
    assert redis.xlen(STREAM) == 1


def test_a_full_redis_holds_the_sender_logged_once_until_there_is_room(redis, caplog):
    fill(redis, lambda: add(redis, busy_request()))
    held = redis.xlen(STREAM)
    buffer = queue.Queue()
    threading.Thread(target=send, args=(redis, buffer), daemon=True).start()
    buffer.put(polled(vehicle()))

    assert not drain(buffer, timeout=2.5 * SEND_RETRY)  # Refused at least twice, and still trying.
    redis.config_set("maxmemory", 0)  # The writer has drained the stream.
    assert drain(buffer, timeout=5 * SEND_RETRY)
    assert redis.xlen(STREAM) == held + 1
    assert caplog.text.count("stream not written (OutOfMemoryError)") == 1


# The loop


def running(redis, handler, groups, *, stopping, connect=no_database):
    """Run the poller loop on `groups`, with requests answered by `handler` and a sender to `redis`."""
    buffer = queue.Queue(maxsize=BUFFER_SIZE)
    threading.Thread(target=send, args=(redis, buffer), daemon=True).start()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = CTABusAPI(http=http, key=KEY, settings=RetrySettings(), sleep=lambda seconds: None)
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        return run(client, redis, buffer, pool, groups, connect=connect, stopping=stopping, tick=0.01)


def test_a_rejected_key_stops_the_loop_after_sending_its_request(redis):
    def handler(request):
        return answer(errors=[{"msg": "Invalid API access key supplied"}])

    assert running(redis, handler, [("22",)], stopping=threading.Event()) == Stopped(key_rejected=True)
    assert redis.xlen(STREAM) == 1


def test_a_stop_lets_the_poll_in_flight_finish_and_sends_it(redis):
    stopping = threading.Event()

    def handler(request):
        stopping.set()  # As SIGTERM does, while the request is out.
        return answer(vehicle(vid="1", rt="22"))

    assert running(redis, handler, [("22",)], stopping=stopping) == Stopped()
    assert redis.xlen(STREAM) == 1


def test_only_groups_that_are_due_are_polled(redis):
    redis.hset(LAST_REQUEST, "36", utc_now().isoformat())  # Polled just now, by a poller that restarted.
    stopping = threading.Event()
    polled_routes = []

    def handler(request):
        polled_routes.append(request.url.params["rt"])
        return answer(vehicle(vid="1", rt=request.url.params["rt"]))

    threading.Timer(0.3, stopping.set).start()
    running(redis, handler, [("22",), ("36",)], stopping=stopping)

    assert polled_routes == ["22"]  # Once: 22's next poll is at least MIN_GAP away.


def test_nothing_is_polled_while_the_buffer_is_full(redis):
    buffer = queue.Queue(maxsize=1)
    buffer.put(polled(vehicle()))  # No sender: Redis is full, so the buffer stays full.
    requests = []
    stopping = threading.Event()
    http = httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request) or answer()))
    client = CTABusAPI(http=http, key=KEY, settings=RetrySettings(), sleep=lambda seconds: None)

    threading.Timer(0.2, stopping.set).start()
    with ThreadPoolExecutor(max_workers=1) as pool:
        ended = run(
            client, redis, buffer, pool, [("22",)], connect=no_database, stopping=stopping, tick=0.01, drain_wait=0.01
        )

    assert requests == []
    assert ended == Stopped(unsent=1)


def test_nothing_is_polled_while_the_daily_limit_blocks(redis):
    redis.set(BLOCKED_UNTIL, (utc_now() + timedelta(hours=1)).isoformat())
    stopping = threading.Event()
    requests = []

    threading.Timer(0.2, stopping.set).start()
    running(redis, lambda request: requests.append(request) or answer(), [("22",)], stopping=stopping)

    assert requests == []


def test_main_names_a_missing_setting_and_exits_one(monkeypatch, caplog):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")

    assert main() == 1
    assert "REDIS_URL: not set" in caplog.text


def test_the_loop_stops_on_an_exception_it_does_not_expect_and_still_sends_what_was_polled(redis, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("not for the log")

    sent = []

    def handler(request):
        sent.append(request)
        monkeypatch.setattr(poller, "poll", boom)  # The next dispatch fails.
        return answer(vehicle(vid="1", rt="22"))

    ended = running(redis, handler, [("22",), ("36",)], stopping=threading.Event())

    assert isinstance(ended.error, RuntimeError)
    assert (ended.key_rejected, ended.unsent) == (False, 0)


def test_start_logs_each_groups_last_request_and_how_long_ago(redis, caplog):
    caplog.set_level(logging.INFO)
    redis.hset(LAST_REQUEST, "22", (DISPATCHED_AT - timedelta(hours=47, minutes=3)).isoformat())

    start_times(redis, [("22",), ("36",)], now=DISPATCHED_AT)

    assert "start: group 22: last request 2026-11-18T15:13:00 UTC, 1 day, 23:03:00 ago" in caplog.text
    assert "start: group 36: no request recorded" in caplog.text


def test_a_rejected_key_is_remembered_for_that_key_only(redis):
    remember_rejection(redis, KEY, at=DISPATCHED_AT)

    assert rejected_at(redis, KEY) == DISPATCHED_AT
    assert rejected_at(redis, "another-fake-key") is None
    assert KEY.encode() not in redis.hgetall(KEY_REJECTED).values()


# The process: main, from its environment, with Bus Tracker answered by a fake transport


@pytest.fixture
def service(redis, redis_server, monkeypatch, tmp_path, caplog):
    """main's environment on the test Redis, one group, signal handlers put back after; returns `serve(handler)`.

    `serve` runs main with Bus Tracker answered by `handler` and returns its exit status.
    """
    key_file = tmp_path / "key"
    key_file.write_text(KEY)
    url = f"redis://{redis_server.get_container_host_ip()}:{redis_server.get_exposed_port(6379)}/0"
    monkeypatch.setenv("REDIS_URL", url)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("CTA_BUS_TRACKER_KEY_FILE", str(key_file))
    monkeypatch.setattr(poller, "load_groups", lambda connect, *, stopping: [("22",)])
    caplog.set_level(logging.INFO)
    saved = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGINT)}
    client = httpx.Client

    def serve(handler):
        monkeypatch.setattr(poller.httpx, "Client", lambda: client(transport=httpx.MockTransport(handler)))
        return main()

    yield serve
    for each, handler in saved.items():
        signal.signal(each, handler)


def sigterm():
    os.kill(os.getpid(), signal.SIGTERM)


def test_sigterm_logs_the_signal_and_exits_zero_after_sending_what_was_polled(service, redis, caplog):
    def handler(request):
        sigterm()  # As Docker's stop does, while the request is out.
        return answer(vehicle(vid="1", rt="22"))

    assert service(handler) == 0
    assert "stop: SIGTERM; every request sent to the stream; exit 0" in caplog.text
    assert redis.xlen(STREAM) == 1


def test_a_rejected_key_logs_and_exits_one_and_is_remembered(service, redis, caplog):
    def handler(request):
        return answer(errors=[{"msg": "Invalid API access key supplied"}])

    assert service(handler) == 1
    assert "stop: key rejected; every request sent to the stream; exit 1" in caplog.text
    assert rejected_at(redis, KEY) is not None


def test_a_key_already_rejected_is_not_sent_and_the_poller_waits_for_a_stop(service, redis, caplog):
    remember_rejection(redis, KEY, at=DISPATCHED_AT)
    requests = []
    threading.Timer(0.2, sigterm).start()

    assert service(lambda request: requests.append(request) or answer()) == 1
    assert requests == []
    assert "CTA rejected this key at 2026-11-20T14:16:00 UTC; not polling" in caplog.text
    assert "stop: SIGTERM while waiting for a new key; nothing polled; exit 1" in caplog.text


def test_an_unhandled_exception_logs_its_type_but_not_its_message_and_exits_one(service, monkeypatch, caplog):
    message = "https://example.invalid/?key=" + "not-for-the-log"  # Built, so the frame's source line differs.

    def boom(*args, **kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(poller, "poll", boom)

    assert service(lambda request: answer()) == 1
    assert "stop: unhandled RuntimeError; every request sent to the stream; exit 1" in caplog.text
    assert "unhandled RuntimeError, raised at:" in caplog.text
    assert "not-for-the-log" not in caplog.text
