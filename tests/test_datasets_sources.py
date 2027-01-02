"""Tests for the sources in chicago_streets.datasets: one a module, and each gives its contract's table."""

import uuid
from collections import Counter
from datetime import datetime, timedelta

import psycopg
import pytest
from conftest import polled, vehicle

from chicago_streets import datasets
from chicago_streets.contracts import contract_of
from chicago_streets.datasets.patterns import patterns
from chicago_streets.datasets.pings import MAX_LAG, pings
from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.ingest.bus_tracker.pattern_store import store_pattern
from chicago_streets.ingest.bus_tracker.patterns import Pattern

SOURCES = datasets.sources()


def test_a_module_has_one_source():
    assert pings in SOURCES
    assert [module for module, n in Counter(source.__module__ for source in SOURCES).items() if n > 1] == []


@pytest.mark.parametrize("source", SOURCES, ids=lambda source: source.__name__)
def test_a_source_gives_the_columns_of_its_contract(source, database):
    rows = source(database_url=database, start=datetime(2026, 11, 20), end=datetime(2026, 11, 21))

    assert rows.collect_schema() == contract_of(source).columns


def test_pings_are_those_on_a_run_known_in_the_span_and_not_over_10_minutes_late(database):
    noon, second = datetime(2026, 11, 20, 12), timedelta(seconds=1)
    end = noon + timedelta(hours=1)
    # By vid: when it was made and committed.
    stored = {
        "early": (noon - 2 * second, noon - second),
        "first": (noon - second, noon),
        "last": (noon, end),
        "after": (noon, end + second),
        "late": (noon - MAX_LAG - second, noon),
        "no run": (noon, noon),
    }
    with psycopg.connect(database, autocommit=True) as conn:
        for vid, (made, known_at) in stored.items():
            local = f"{made - timedelta(hours=6):%Y%m%d %H:%M:%S}"  # CST.
            record = vehicle(vid=vid, tmstmp=local)
            writer.write_request(conn, polled(record, poll_id=uuid.uuid4()))
            conn.execute("UPDATE positions SET inserted_at = %s WHERE vid = %s", (known_at, vid))
        conn.execute("UPDATE positions SET stst = NULL WHERE vid = 'no run'")

    assert sorted(pings(database, noon, end).collect()["vid"]) == ["first", "last"]


def test_patterns_are_the_newest_stored_before_the_span_and_those_stored_in_it(database):
    noon, minute = datetime(2026, 11, 20, 12), timedelta(minutes=1)
    end = noon + timedelta(hours=1)
    day_before = noon - timedelta(days=1)
    # By pid: when each version was fetched and stored, and the pid's first position.
    stored = {
        1: ([noon - 3 * minute, noon - 2 * minute, noon, end, end + minute], None),
        2: ([noon + 5 * minute], day_before),  # Backdated to before the span, but nobody had it until 12:05.
        3: ([end + minute], day_before),
    }
    with psycopg.connect(database, autocommit=True) as conn:
        for pid, (times, first_position) in stored.items():
            for n, known_at in enumerate(times):
                stop = {"seq": 1, "lat": 41.9, "lon": -87.7, "typ": "S", "stpid": "9101", "stpnm": "First", "pdist": n}
                waypoint = {"seq": 2, "lat": 41.9, "lon": -87.6, "typ": "W", "pdist": 0.0}
                record = {"pid": pid, "ln": 1500.0, "rtdir": "Eastbound", "dtrid": None, "pt": [stop, waypoint]}
                with conn.transaction():
                    store_pattern(conn, Pattern.from_record(record), fetched_at=known_at, first_position=first_position)
                    conn.execute(
                        "UPDATE pattern_version SET inserted_at = %s WHERE pid = %s AND last_seen = %s",
                        (known_at, pid, known_at),
                    )

    rows = patterns(database, noon, end).sort("pid", "known_at").collect()
    assert rows.select("pid", "stpid", "pdist", "known_at").rows() == [
        (1, "9101", 1.0, noon - 2 * minute),
        (1, "9101", 2.0, noon),
        (1, "9101", 3.0, end),
        (2, "9101", 0.0, noon + 5 * minute),
    ]
