"""Tests for chicago_streets.ingest.poller: when a group is polled next, and what one poll hands on (note 0004)."""

import queue
from datetime import datetime, timedelta

import httpx
import psycopg
from conftest import NO_DATA, POLLED_AT, body, gtfs_zip, vehicle
from redis import Redis

from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.ingest.gtfs.schedule import RouteTrips
from chicago_streets.ingest.poller import (
    BLOCKED_UNTIL,
    LAST_REQUEST,
    MIN_GAP,
    NO_SCHEDULE_WAIT,
    groups,
    next_request,
    poll,
    poll_id,
    request_count_key,
)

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


def drain(buffer):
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

    handed_on = drain(buffer)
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

    assert [p.record.http_status for p in drain(buffer)] == [503] * 4
    assert outcome.next_at == DISPATCHED_AT + MIN_GAP


def test_the_daily_limit_blocks_polling_until_midnight_in_chicago(redis):
    buffer = queue.Queue()
    client = api(answer(errors=[{"msg": LIMIT}]))

    outcome = poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    midnight = datetime(2026, 11, 21, 6)  # Midnight in Chicago, in CST.
    assert outcome.blocked_until == midnight
    assert redis.get(BLOCKED_UNTIL) == midnight.isoformat().encode()
    assert [p.record.error for p in drain(buffer)] == ["DailyLimitExceeded"]


def test_a_rejected_key_stops_the_poller_after_handing_on_its_request(redis):
    buffer = queue.Queue()
    client = api(answer(errors=[{"msg": "Invalid API access key supplied"}]))

    outcome = poll(client, redis, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert outcome.stop
    assert [p.record.error for p in drain(buffer)] == ["KeyRejected"]


def test_a_poll_goes_on_when_redis_is_down():
    down = Redis(host="localhost", port=1, socket_connect_timeout=0.1)
    buffer = queue.Queue()
    client = api(answer(vehicle(vid="1", rt="22")))

    poll(client, down, buffer, ("22",), dispatched_at=DISPATCHED_AT, connect=no_database)

    assert [[v.vid for v in p.record.parsed] for p in drain(buffer)] == [["1"]]
