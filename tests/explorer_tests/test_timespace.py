"""The time-space endpoints on a small made-up day: two patterns that share a road, a missing trip and a hole."""

import json
from datetime import date, datetime, timedelta

import polars as pl
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.store import Store
from chicago_streets_explorer.views.timespace import HOLE_RUNS, day_holes, day_start

DAY = date(2026, 12, 17)
START = datetime(2026, 12, 17, 6)  # Second 0 of the service day, in UTC.
V = datetime(2026, 12, 1)
MS = pl.Datetime("ms")
EIGHT = 8 * 3600
# Pattern 1 runs A B C D. Pattern 2 joins it at C from another street. Pattern 3 shares only D.
STOPS = {1: ["A", "B", "C", "D"], 2: ["X", "C", "D"], 3: ["Y", "D"]}


def at(seconds):
    return START + timedelta(seconds=seconds)


def label(vid, stst, pid, stop, left, *, due=None, withdrawn=False):
    delay = None if due is None else float(left - due)
    return {
        "rt": "9", "vid": vid, "stst": stst, "stpid": stop, "visit": 1, "seq": STOPS[pid].index(stop) + 1,
        "pid": pid, "version": V, "departed_at": at(left), "scheduled_at": None if due is None else at(due),
        "delay_s": delay, "bracket_s": 30.0, "withdrawn": withdrawn,
    }  # fmt: skip


LABELS = [
    *[label("7", EIGHT, 1, s, EIGHT + 300 * i + 60, due=EIGHT + 300 * i) for i, s in enumerate("ABCD")],
    # The bus behind has no label at A and none at D.
    *[label("8", EIGHT + 600, 1, s, EIGHT + 930 + 300 * i, due=EIGHT + 900 + 300 * i) for i, s in enumerate("BC")],
    label("5", EIGHT + 500, 2, "C", EIGHT + 700, due=EIGHT + 700),
    label("5", EIGHT + 500, 2, "D", EIGHT + 1010, due=EIGHT + 1000),
    label("6", EIGHT, 3, "D", EIGHT + 100, due=EIGHT + 100),
]
RUNS = [("7", EIGHT, 1), ("8", EIGHT + 600, 1), ("5", EIGHT + 500, 2), ("6", EIGHT, 3)]


@pytest.fixture
def folder(tmp_path):
    day = tmp_path / f"day={DAY}"
    day.mkdir()
    points = [
        {"pid": pid, "version": V, "seq": n + 1, "typ": "S", "stpid": s, "stpnm": f"Stop {s}", "pdist": 1000.0 * n}
        for pid, stops in STOPS.items()
        for n, s in enumerate(stops)
    ]
    pl.DataFrame(points, schema_overrides={"version": MS, "pid": pl.Int32}).write_parquet(
        tmp_path / "pattern_points.parquet"
    )
    versions = [{"pid": pid, "version": V, "rtdir": "Northbound", "ln": 3000.0} for pid in STOPS]
    pl.DataFrame(versions, schema_overrides={"version": MS, "pid": pl.Int32}).write_parquet(
        tmp_path / "pattern_versions.parquet"
    )
    types = {"version": MS, "departed_at": MS, "scheduled_at": MS, "pid": pl.Int32, "stst": pl.Int32, "visit": pl.Int16}
    pl.DataFrame(LABELS, schema_overrides=types).write_parquet(day / "labels.parquet")
    runs = [
        {"rt": "9", "vid": vid, "stst": stst, "pids": [pid], "first_ping": at(stst), "last_ping": at(stst + 1200)}
        for vid, stst, pid in RUNS
    ]
    pl.DataFrame(
        runs, schema_overrides={"stst": pl.Int32, "pids": pl.List(pl.Int32), "first_ping": MS, "last_ping": MS}
    ).write_parquet(day / "runs.parquet")
    pings = [
        {"rt": "9", "vid": "7", "stst": EIGHT, "pid": 1, "tmstmp": at(EIGHT + 60 + 30 * i), "pdist": 100 * i}
        | {"verdict": "kept" if i else "before_start", "speed_mph": 5.0}
        for i in range(3)
    ]
    pl.DataFrame(pings, schema_overrides={"stst": pl.Int32, "pid": pl.Int32, "tmstmp": MS}).write_parquet(
        day / "pings.parquet"
    )
    missing = {"rt": "9", "trip_id": "t", "pid": 1, "stst": EIGHT + 1200, "maybe_run": False, "route_pings": 4}
    pl.DataFrame([missing], schema_overrides={"stst": pl.Int32, "pid": pl.Int32}).write_parquet(
        day / "missing_trips.parquet"
    )
    (day / "manifest.json").write_text(json.dumps({"day": str(DAY), "exported_at": 1}))
    return tmp_path


@pytest.fixture
def client(folder):
    return TestClient(create_app(Settings(data_dir=folder)))


def rows(response):
    assert response.status_code == 200
    return pa.ipc.open_stream(response.content).read_all().to_pylist()


def test_a_service_day_starts_at_chicago_midnight_and_an_hour_off_it_when_the_clocks_change():
    assert day_start(DAY) == START
    assert day_start(date(2026, 11, 1)) == datetime(2026, 11, 1, 6)


def test_a_bus_on_another_pattern_is_placed_on_the_stops_it_shares_when_there_are_two(client):
    found = rows(client.get(f"/api/timespace/{DAY}/1/departures"))

    assert {(r["vid"], r["place"]) for r in found if r["pid"] == 2} == {("5", 2), ("5", 3)}
    assert "6" not in {r["vid"] for r in found}  # Pattern 3 shares only D.


def test_a_stop_without_a_label_takes_its_due_time_from_the_nearest_trip(client):
    found = {(r["stst"], r["place"]): r for r in rows(client.get(f"/api/timespace/{DAY}/1/timetable")) if r["pid"] == 1}

    exact, borrowed, missing = found[EIGHT + 600, 1], found[EIGHT + 600, 3], found[EIGHT + 1200, 3]
    assert (exact["due"], exact["estimated"]) == (EIGHT + 900, False)
    assert (borrowed["due"], borrowed["estimated"]) == (EIGHT + 1500, True)
    assert (missing["due"], missing["kind"], missing["trip_id"], missing["route_pings"]) == (
        EIGHT + 2100, "missing", "t", 4,
    )  # fmt: skip
    assert exact["route_pings"] is None


def test_a_ping_carries_its_verdict_and_the_delay_at_the_nearest_departure(client):
    found = rows(client.get(f"/api/timespace/{DAY}/1/pings?rt=9"))

    assert [(r["verdict"], r["delay_s"]) for r in found] == [("before_start", 60.0), ("kept", 60.0), ("kept", 60.0)]


def test_patterns_are_ranked_by_runs_with_their_waits_and_missing_trips(client):
    first, *_ = client.get(f"/api/timespace/{DAY}/patterns").json()

    assert (first["pid"], first["runs"], first["missing"]) == (1, 2, 1)
    assert (first["first_stop"], first["last_stop"]) == ("Stop A", "Stop D")
    # At C: bus 7 at 660 s, bus 5 at 700 s and bus 8 at 1,230 s.
    assert (first["longest_s"], first["median_s"], first["bunched"]) == (530.0, 285.0, 0.5)


def test_the_stops_are_the_chosen_patterns_and_a_pattern_that_did_not_run_is_a_404(client):
    found = client.get(f"/api/timespace/{DAY}/1/stops").json()

    assert ([s["stpid"] for s in found["stops"]], found["rt"], found["versions"]) == (["A", "B", "C", "D"], "9", 1)
    assert client.get(f"/api/timespace/{DAY}/99/stops").status_code == 404


def test_a_hole_is_when_many_runs_are_out_and_few_pings_arrive(folder):
    day = folder / f"day={DAY}"
    minute = 60
    runs = [{"first_ping": at(0), "last_ping": at(20 * minute)} for _ in range(HOLE_RUNS)]
    pl.DataFrame(runs, schema={"first_ping": MS, "last_ping": MS}).write_parquet(day / "runs.parquet")
    pings = [
        {"tmstmp": at(m * minute), "verdict": "no_pattern" if m in (15, 16, 17) else "kept"}
        for m in range(21)
        if m not in (3, 7, 8, 9, 10)  # One quiet minute isn't a hole.
        for _ in range(2 * HOLE_RUNS)
    ]
    pl.DataFrame(pings, schema={"tmstmp": MS, "verdict": pl.String}).write_parquet(day / "pings.parquet")

    epoch = (START - datetime(1970, 1, 1)) // timedelta(milliseconds=1)
    found = [
        (h["kind"], (h["from"] - epoch) / 60_000, (h["to"] - epoch) / 60_000)
        for h in day_holes(Store(data_dir=folder), DAY)
    ]
    assert found == [("silent", 7, 11), ("unjudged", 15, 18)]
