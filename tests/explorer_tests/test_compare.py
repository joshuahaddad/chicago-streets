"""The compare endpoints on three made-up days, with a new pattern for the same road on the last."""

import json
from datetime import date, datetime, timedelta

import polars as pl
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.settings import Settings

DAYS = [date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 20)]
V1, V2 = datetime(2026, 12, 1), datetime(2026, 12, 20)
MS = pl.Datetime("ms")
NOON = 12 * 3600
# Pattern 1 is stored twice. Pattern 2 is its road under a new number, 100 ft longer before B. Pattern 3 passes the
# same stops the long way round.
FEET = {1: [0, 1000, 2000, 3000], 2: [0, 1100, 2100, 3100], 3: [0, 1000, 9000, 10_000]}
STOPS = "ABCD"


def at(day, seconds):
    return datetime(day.year, day.month, day.day, 6) + timedelta(seconds=seconds)


def run(day, vid, pid, times, *, stst=NOON, version=V1, bracket=30.0, due=None):
    """One run's labels: `times` are seconds after `stst` at A, B, C and D, None for a stop with no label."""
    return [
        {
            "day": day, "rt": "9", "vid": vid, "stst": stst, "stpid": STOPS[i], "visit": 1, "seq": i + 1, "pid": pid,
            "version": version, "arrived_at": at(day, stst + t), "departed_at": at(day, stst + t),
            "scheduled_at": None if due is None else at(day, stst + due[i]), "delay_s": None, "bracket_s": bracket,
            "withdrawn": False,
        }
        for i, t in enumerate(times)
        if t is not None
    ]  # fmt: skip


DUE = [0, 100, 200, 300]
RUNS = [
    run(DAYS[0], "7", 1, [0, 110, 210, 310], due=DUE),
    run(DAYS[0], "8", 1, [0, 100, 200, 400], stst=NOON + 900, due=DUE),
    run(DAYS[1], "7", 1, [0, 150, 250, 350], due=DUE),
    run(DAYS[1], "8", 1, [0, 100, 200, 300], stst=NOON + 900, bracket=500.0),
    run(DAYS[2], "7", 2, [0, 130, 230, 330], version=V2, due=[0, 120, 220, 320]),
    run(DAYS[2], "9", 3, [0, 100, 900, 1000], version=V2),
    run(DAYS[2], "8", 1, [0, 120, 220, 320], stst=NOON + 900, version=V2),
]


def write_day(folder, day, runs, pings):
    path = folder / f"day={day}"
    path.mkdir()
    types = {"version": MS, "arrived_at": MS, "departed_at": MS, "scheduled_at": MS, "delay_s": pl.Float64}
    small = {"pid": pl.Int32, "stst": pl.Int32, "visit": pl.Int16}
    labels = pl.DataFrame([row for r in RUNS for row in r if row["day"] == day], schema_overrides=types | small)
    labels.drop("day").write_parquet(path / "labels.parquet")
    columns = {
        "rt": pl.String, "vid": pl.String, "stst": pl.Int32, "rts": pl.List(pl.String), "pids": pl.List(pl.Int32),
        "first_ping": MS, "last_ping": MS, "trip_id": pl.String, "des": pl.String, "tablockid": pl.String,
        "pings": pl.Int32, "stops_expected": pl.Int32, "stops_labelled": pl.Int32, "median_delay_s": pl.Float64,
    }  # fmt: skip
    pl.DataFrame(runs, schema=columns).write_parquet(path / "runs.parquet")
    pl.DataFrame(
        pings,
        schema={"rt": pl.String, "vid": pl.String, "stst": pl.Int32, "tmstmp": MS, "gap_s": pl.Float64}
        | {"lat": pl.Float64, "lon": pl.Float64, "verdict": pl.String},
        orient="row",
    ).write_parquet(path / "pings.parquet")
    (path / "manifest.json").write_text(json.dumps({"day": str(day), "exported_at": 1}))


def run_row(day, vid, pid, first, last, stst=NOON, trip="682001"):
    return {
        "rt": "9", "vid": vid, "stst": stst, "rts": ["9"], "pids": [pid], "first_ping": at(day, first),
        "last_ping": at(day, last), "trip_id": trip, "pings": 2,
    }  # fmt: skip


@pytest.fixture
def client(tmp_path):
    versions = [(pid, v) for pid in FEET for v in (V1, V2) if (pid, v) != (2, V1)]
    points = [
        {"pid": pid, "version": v, "seq": i + 1, "typ": "S", "stpid": STOPS[i], "stpnm": f"Stop {STOPS[i]}"}
        | {"pdist": float(feet)}
        for pid, v in versions
        for i, feet in enumerate(FEET[pid])
    ]
    pl.DataFrame(points, schema_overrides={"version": MS, "pid": pl.Int32}).write_parquet(
        tmp_path / "pattern_points.parquet"
    )
    known = [{"pid": pid, "version": v, "rtdir": "Northbound", "ln": float(FEET[pid][-1])} for pid, v in versions]
    pl.DataFrame(known, schema_overrides={"version": MS, "pid": pl.Int32}).write_parquet(
        tmp_path / "pattern_versions.parquet"
    )
    first, second, third = DAYS
    # On the first day bus 7 begins a second run 100 s before its first ends, and 5 miles away 60 s later.
    write_day(
        tmp_path,
        first,
        [run_row(first, "7", 1, NOON, NOON + 1000), run_row(first, "7", 1, NOON + 900, NOON + 2000, NOON + 900)],
        [
            ("9", "7", NOON, at(first, NOON), None, 41.8, -87.6, "kept"),
            ("9", "7", NOON, at(first, NOON + 840), 840.0, 41.8, -87.6, "kept"),
            ("9", "7", NOON + 900, at(first, NOON + 900), None, 41.8725, -87.6, "kept"),
        ],
    )
    write_day(tmp_path, second, [run_row(second, "7", 1, NOON, NOON + 400)], [])
    write_day(tmp_path, third, [run_row(third, "7", 2, NOON, NOON + 400, trip="683001")], [])
    return TestClient(create_app(Settings(data_dir=tmp_path)))


def rows(response):
    assert response.status_code == 200
    return pa.ipc.open_stream(response.content).read_all().to_pylist()


def test_days_have_their_kind_and_the_schedule_their_trips_are_from(client):
    found = client.get("/api/compare/days").json()

    assert [(d["day"], d["kind"], d["schedule"]) for d in found] == [
        ("2026-12-17", "weekday", "682"),
        ("2026-12-18", "weekday", "682"),
        ("2026-12-20", "sunday", "683"),
    ]


def test_a_new_pattern_on_the_same_road_is_compared_and_one_that_goes_round_is_not(client):
    # A to B differs by 100 ft in 1,000, so only the stretch from B on is one road. Between A and D it is 3 % off.
    legs = rows(client.get("/api/compare/pattern/1/legs?rt=9"))

    last_day = [(r["vid"], r["leg"], round(r["took_s"])) for r in legs if r["day"] == str(DAYS[2])]
    assert last_day == [
        ("7", 1, 100),
        ("7", 2, 100),
        ("8", 0, 120),
        ("8", 1, 100),
        ("8", 2, 100),
        ("9", 0, 100),
        ("9", 2, 100),
    ]


def test_every_stored_version_of_the_pattern_counts(client):
    """A run on the older version and one on the newer are both timed, whichever version the stops come from."""
    timed = rows(client.get("/api/compare/pattern/1/runs?rt=9"))

    assert [(r["day"], r["vid"], r["took_s"], r["scheduled_s"]) for r in timed] == [
        ("2026-12-17", "7", 310, 300),
        ("2026-12-17", "8", 400, 300),
        ("2026-12-18", "7", 350, 300),
        # Bus 8 on the 18th was interpolated across 500 s, so its time isn't sure.
        ("2026-12-20", "8", 320, None),
    ]


def test_the_road_says_which_stops_its_times_are_between_and_whose_buses_ran_it(client):
    found = client.get("/api/compare/pattern/1").json()

    assert (found["rt"], found["from_place"], found["to_place"], found["cuts"]) == ("9", 0, 3, [0, 1, 2, 3])
    assert [(p["pid"], p["timed"]) for p in found["patterns"]] == [(1, 4)]


def test_a_trip_has_every_days_departures_with_the_timetable_from_its_start(client):
    found = rows(client.get(f"/api/compare/trip/1/{NOON}?rt=9"))

    assert {r["day"] for r in found} == {"2026-12-17", "2026-12-18"}
    assert [r["due_s"] for r in found[:4]] == DUE
    listed = client.get("/api/compare/trips/1?rt=9").json()
    assert [(t["stst"], t["days"], t["spread_s"]) for t in listed] == [(NOON, 2, 40), (NOON + 900, 2, 80)]
    assert client.get("/api/compare/trip/1/5").status_code == 404


def test_a_stop_has_the_departures_of_one_route_in_order(client):
    found = client.get("/api/compare/stop/B").json()
    left = rows(client.get("/api/compare/stop/B/departures?rt=9"))

    assert (found["stpnm"], found["rt"], found["routes"]) == ("Stop B", "9", [{"rt": "9", "departures": 7}])
    assert len(left) == 7
    assert [r["vid"] for r in left if r["day"] == "2026-12-17"] == ["7", "8"]
    assert client.get("/api/compare/stop/Z").status_code == 404


def test_a_bus_on_two_runs_at_once_and_too_far_apart_is_found(client):
    listed = client.get("/api/compare/buses").json()
    found = client.get("/api/compare/bus/7").json()

    assert [(b["vid"], b["runs"], b["overlaps"], b["longest_overlap_s"]) for b in listed] == [("7", 4, 1, 100)]
    assert [(s["stst"], s["to"] - s["from"]) for s in found["silences"]] == [(NOON, 840_000)]
    [jump] = found["jumps"]
    assert (jump["from_stst"], jump["stst"], round(jump["mph"])) == (NOON, NOON + 900, 300)
    assert client.get("/api/compare/bus/1").status_code == 404


def test_patterns_are_listed_over_all_days(client):
    found = client.get("/api/compare/patterns?rt=9").json()

    assert [(p["pid"], p["runs"], p["days"], p["last_day"]) for p in found] == [
        (1, 3, 2, "2026-12-18"),
        (2, 1, 1, "2026-12-20"),
    ]
