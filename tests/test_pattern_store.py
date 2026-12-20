"""Tests for ingest.bus_tracker.pattern_store: patterns stored as versions, timed by when seen (note 0006)."""

import dataclasses
import json
import threading
import uuid
from datetime import datetime, timedelta

import psycopg
import pytest
from conftest import polled, vehicle

from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.ingest.bus_tracker.pattern_store import content_hash, store_pattern, write_request
from chicago_streets.ingest.bus_tracker.patterns import Pattern
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord

PID = 9001
T0 = datetime(2026, 12, 5, 10, 0, 0)  # Naive UTC, as every stored time is.


def made_up_pattern(*, pid=PID, second_stop_pdist=720.0, rtdir="Eastbound", dtrid=None):
    """A made-up pattern in CTA's shape (tests/fixtures/bus_tracker): stops and a waypoint, invented."""
    return Pattern.from_record(
        {
            "pid": pid,
            "ln": 1500.0,
            "rtdir": rtdir,
            "dtrid": dtrid,
            "pt": [
                {"seq": 1, "lat": 41.9, "lon": -87.7, "typ": "S", "stpid": "9101", "stpnm": "Example & First",
                 "pdist": 0.0},
                {"seq": 2, "lat": 41.9, "lon": -87.699, "typ": "W", "pdist": 0.0},
                {"seq": 3, "lat": 41.9001, "lon": -87.697, "typ": "S", "stpid": "9102", "stpnm": "Example & Second",
                 "pdist": second_stop_pdist},
                {"seq": 4, "lat": 41.9002, "lon": -87.695, "typ": "S", "stpid": "9103", "stpnm": "Example & Third",
                 "pdist": 1500.0},
            ],
        }
    )  # fmt: skip


A = made_up_pattern()
B = made_up_pattern(second_stop_pdist=800.0)  # A stop moved 80 ft along the route.


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def store(conninfo, pattern, minutes, *, first_position=None):
    with psycopg.connect(conninfo, autocommit=True) as conn, conn.transaction():
        return store_pattern(conn, pattern, fetched_at=at(minutes), first_position=first_position)


def versions(conninfo, pid=PID):
    with psycopg.connect(conninfo) as conn:
        return conn.execute(
            "SELECT first_seen, last_seen, content_hash FROM pattern_version WHERE pid = %s ORDER BY first_seen",
            (pid,),
        ).fetchall()


def points(conninfo, first_seen, pid=PID):
    with psycopg.connect(conninfo) as conn:
        return conn.execute(
            "SELECT seq, typ, stpid, pdist FROM pattern_point WHERE pid = %s AND first_seen = %s ORDER BY seq",
            (pid, first_seen),
        ).fetchall()


# The hash


def test_the_hash_is_the_same_for_the_same_content_and_differs_on_any_stored_field():
    assert content_hash(A) == content_hash(made_up_pattern())
    changed = [B, made_up_pattern(rtdir="Westbound"), made_up_pattern(dtrid="00000000-0000-4000-8000-000000000001")]
    assert len({content_hash(p) for p in [A, *changed]}) == 4
    assert content_hash(dataclasses.replace(A, ln=1501.0)) != content_hash(A)


def test_the_hash_ignores_the_pid():
    assert content_hash(made_up_pattern(pid=9002)) == content_hash(A)


# Versions


def test_a_first_fetch_stores_a_version_and_every_point_with_waypoints_pdist_null(database):
    assert store(database, A, 0) == "first"

    assert versions(database) == [(at(0), at(0), content_hash(A))]
    assert points(database, at(0)) == [(1, "S", "9101", 0.0), (2, "W", None, None), (3, "S", "9102", 720.0),
                                       (4, "S", "9103", 1500.0)]  # fmt: skip


def test_a_repeated_fetch_with_the_same_content_only_moves_last_seen(database):
    store(database, A, 0)
    assert store(database, A, 60) == "seen"
    assert store(database, A, 120) == "seen"

    assert versions(database) == [(at(0), at(120), content_hash(A))]
    assert len(points(database, at(0))) == 4


def test_last_seen_never_moves_back(database):
    store(database, A, 0)
    store(database, A, 120)
    store(database, A, 60)

    assert versions(database) == [(at(0), at(120), content_hash(A))]


def test_a_changed_fetch_adds_a_version_from_its_fetch_time(database):
    store(database, A, 0)
    store(database, A, 60)
    assert store(database, B, 120) == "changed"

    assert versions(database) == [(at(0), at(60), content_hash(A)), (at(120), at(120), content_hash(B))]
    assert points(database, at(120))[2] == (3, "S", "9102", 800.0)


def test_a_pattern_that_changes_back_is_a_third_version(database):
    for pattern, minutes in [(A, 0), (A, 60), (B, 120), (B, 180), (A, 240)]:
        store(database, pattern, minutes)

    assert versions(database) == [
        (at(0), at(60), content_hash(A)),
        (at(120), at(180), content_hash(B)),
        (at(240), at(240), content_hash(A)),
    ]


def test_a_first_version_is_backdated_to_the_pids_first_position(database):
    store(database, A, 600, first_position=at(0))

    assert versions(database) == [(at(0), at(600), content_hash(A))]


def test_only_the_first_version_is_backdated(database):
    store(database, A, 600, first_position=at(0))
    store(database, B, 660, first_position=at(0))

    assert [v[:2] for v in versions(database)] == [(at(0), at(600)), (at(660), at(660))]


def test_a_first_position_after_the_fetch_does_not_start_the_version_late(database):
    store(database, A, 0, first_position=at(5))

    assert versions(database) == [(at(0), at(0), content_hash(A))]


def test_a_changed_fetch_older_than_the_latest_version_stores_nothing(database):
    store(database, A, 0)
    store(database, A, 120)

    assert store(database, B, 60) == "stale"
    assert versions(database) == [(at(0), at(120), content_hash(A))]


# Two writers at once


def store_in_thread(conninfo, pattern, minutes, outcomes):
    def target():
        outcomes.append(store(conninfo, pattern, minutes))

    thread = threading.Thread(target=target)
    thread.start()
    return thread


@pytest.mark.parametrize(
    ("seeded", "first", "second", "expected"),
    [
        # Both are first fetches of one pid: one version. The second commits an older fetch of the same content,
        # which moves nothing.
        (False, (A, 120), (A, 60), [(at(120), at(120), "A")]),
        # The later fetch commits first with new content; the older fetch then finds itself stale.
        (True, (B, 120), (A, 60), [(at(0), at(0), "A"), (at(120), at(120), "B")]),
        # The older fetch commits first; the newer one then adds its version after it.
        (True, (A, 60), (B, 120), [(at(0), at(60), "A"), (at(120), at(120), "B")]),
    ],
)
def test_two_writers_on_one_pid_take_turns_and_store_no_overlap(database, seeded, first, second, expected):
    if seeded:
        store(database, A, 0)  # A version is already stored when the two writers start.
    outcomes = []
    with psycopg.connect(database, autocommit=True) as conn:
        with conn.transaction():
            outcomes.append(store_pattern(conn, first[0], fetched_at=at(first[1])))
            thread = store_in_thread(database, *second, outcomes)
            thread.join(timeout=0.5)
            assert thread.is_alive(), "the second writer must wait for the first's commit"
        thread.join(timeout=10)

    names = {content_hash(A): "A", content_hash(B): "B"}
    assert [(f, last, names[h]) for f, last, h in versions(database)] == expected
    assert len(outcomes) == 2


def test_versions_that_overlap_are_refused_even_without_the_lock(database):
    store(database, A, 0)
    store(database, A, 120)
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.ExclusionViolation):
        conn.execute(
            "INSERT INTO pattern_version VALUES (%s, %s, %s, %s, 'Eastbound', NULL, 1500.0)",
            (PID, at(60), at(60), content_hash(B)),
        )


# One request into Postgres

FETCH = uuid.UUID("00000000-0000-5000-8000-0000000000aa")


def record(*patterns, started=T0):
    raw = json.dumps({"bustime-response": {"ptr": [{"pid": p.pid} for p in patterns]}}).encode()
    return RequestRecord(
        request=RequestArgs(call="getpatterns", params={"pid": ",".join(str(p.pid) for p in patterns)}),
        raw=raw,
        http_status=200,
        error=None,
        request_start_time=started,
        request_end_time=started + timedelta(seconds=2),
        parsed=patterns,
    )


def counts(conninfo):
    with psycopg.connect(conninfo) as conn:
        return {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed table names
            for table in ("request_log", "raw_body", "pattern_version", "pattern_point")
        }


def write(conninfo, request_record, first_positions=None):
    with psycopg.connect(conninfo, autocommit=True) as conn:
        return write_request(
            conn, poll_id=FETCH, request_number=1, record=request_record, first_positions=first_positions or {}
        )


def test_a_request_is_logged_with_its_body_and_its_patterns(database):
    outcomes = write(database, record(A, made_up_pattern(pid=9002)))

    assert outcomes == {"first": 2}
    assert counts(database) == {"request_log": 1, "raw_body": 1, "pattern_version": 2, "pattern_point": 8}
    with psycopg.connect(database) as conn:
        logged = conn.execute("SELECT call, params, request_start_time FROM request_log").fetchall()
    assert logged == [("getpatterns", {"pid": "9001,9002"}, at(0))]


def test_a_replayed_request_adds_no_rows_and_moves_nothing(database):
    write(database, record(A, started=at(0)))
    write(database, record(A, started=at(0)))

    assert counts(database) == {"request_log": 1, "raw_body": 1, "pattern_version": 1, "pattern_point": 4}
    assert versions(database) == [(at(0), at(0), content_hash(A))]


def test_a_request_takes_its_fetch_time_from_before_it_was_sent(database):
    write(database, record(A, started=at(0)))
    write(database, dataclasses.replace(record(B, started=at(60)), request_end_time=at(61)))

    assert [v[:2] for v in versions(database)] == [(at(0), at(0)), (at(60), at(60))]


def test_a_request_backdates_a_new_pid_to_its_first_position(database):
    write(database, record(A, started=at(600)), first_positions={PID: at(0)})

    assert [v[:2] for v in versions(database)] == [(at(0), at(600))]


def test_a_write_that_fails_leaves_no_rows(database):
    broken = dataclasses.replace(A, points=(*A.points, A.points[0]))  # seq 1 twice: the key refuses it.

    with pytest.raises(psycopg.errors.UniqueViolation):
        write(database, record(broken))

    assert counts(database) == {"request_log": 0, "raw_body": 0, "pattern_version": 0, "pattern_point": 0}


# The as-of view

POSITION_POLL = uuid.UUID("00000000-0000-5000-8000-0000000000bb")


def store_positions(conninfo, *tmstmps, pid=PID):
    """One position of pid at each local time `HH:MM:SS` on 5 December 2026 (CST: UTC is 6 hours later)."""
    vehicles = [vehicle(vid=f"8{n:03}", tmstmp=f"20261205 {t}", pid=pid) for n, t in enumerate(tmstmps)]
    with psycopg.connect(conninfo, autocommit=True) as conn:
        writer.write_request(conn, polled(*vehicles, poll_id=POSITION_POLL))


def test_each_position_joins_its_version_and_the_gaps_join_none(database):
    # A seen 10:00-11:00 UTC, B 12:00-13:00, A again 14:00-15:00.
    for pattern, minutes in [(A, 0), (A, 60), (B, 120), (B, 180), (A, 240), (A, 300)]:
        store(database, pattern, minutes)
    # Local times, 6 hours behind UTC: inside A, the gap, inside B, B's last_seen, the gap, inside the second A.
    store_positions(database, "04:30:00", "05:30:00", "06:30:00", "07:00:00", "07:30:00", "08:30:00")
    store_positions(database, "06:30:00", pid=9002)  # Another pid, with no version.

    with psycopg.connect(database) as conn:
        joined = conn.execute(
            "SELECT pid, tmstmp, version_first_seen FROM position_version ORDER BY pid, tmstmp"
        ).fetchall()
    assert joined == [
        (PID, at(30), at(0)),
        (PID, at(90), None),
        (PID, at(150), at(120)),
        (PID, at(180), at(120)),
        (PID, at(210), None),
        (PID, at(270), at(240)),
        (9002, at(150), None),
    ]
