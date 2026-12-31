"""Replay's endpoints: when a bus is on the map, what each minute counts, and which pings a stretch needs."""

import json
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.export.day import write_parquet
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.views.replay import day_start

DAY = date(2026, 12, 17)
NINE = 9 * 3600
V1 = datetime(2026, 12, 1)
MS = pl.Datetime("ms")


def at(seconds):
    """A time `seconds` after 09:00 in Chicago, naive UTC."""
    return datetime(2026, 12, 17, 15) + timedelta(seconds=seconds)


def pings(vid, stst, rt, *rows, pid=1):
    """Pings from (seconds after 09:00, pdist)."""
    return [
        {"vid": vid, "stst": stst, "rt": rt, "pid": pid, "version": V1 if pid == 1 else None, "tmstmp": at(s)}
        | {"lat": 41.88, "lon": -87.63, "hdg": 90, "pdist": pdist, "verdict": "kept", "speed_mph": 9.96}
        | {"place_error_ft": 12.4}
        for s, pdist in rows
    ]


ROWS = [
    # Quiet from 09:02:30 to 09:10, then to the end of its 9,000 ft pattern.
    *pings("7", 1, "9", (0, 0), (30, 500), (600, 6000), (630, 9000)),
    # Its next run, on another route, 40 s later.
    *pings("7", 2, "X9", (670, 0), (700, 4000)),
    *pings("8", 1, "20", (0, 9000), pid=99),
]


@pytest.fixture
def client(tmp_path):
    day = tmp_path / f"day={DAY}"
    day.mkdir()
    schema = {"stst": pl.Int32, "pid": pl.Int32, "version": MS, "tmstmp": MS, "hdg": pl.Int32, "pdist": pl.Int32}
    write_parquet(pl.DataFrame(ROWS, schema_overrides=schema), day / "pings.parquet")
    labels = [("7", 1, at(20), 60.0, False), ("7", 1, at(25), 999.0, True), ("7", 1, at(610), 300.0, False)]
    names = {"vid": pl.String, "stst": pl.Int32, "departed_at": MS, "delay_s": pl.Float64, "withdrawn": pl.Boolean}
    write_parquet(pl.DataFrame(labels, schema=names, orient="row"), day / "labels.parquet")
    points = [(1, V1, 1, "S", "A", "First", 41.88, -87.63, 0.0), (1, V1, 2, "W", None, None, 41.88, -87.6, 9000.0)]
    names = ["pid", "version", "seq", "typ", "stpid", "stpnm", "lat", "lon", "pdist"]
    kinds = {"pid": pl.Int32, "version": MS, "seq": pl.Int32}
    write_parquet(
        pl.DataFrame(points, schema=names, orient="row", schema_overrides=kinds), tmp_path / "pattern_points.parquet"
    )
    versions = {"pid": [1], "version": [V1], "rtdir": ["Eastbound"], "ln": [9000.0]}
    write_parquet(
        pl.DataFrame(versions, schema_overrides={"pid": pl.Int32, "version": MS}), tmp_path / "pattern_versions.parquet"
    )
    (day / "manifest.json").write_text(json.dumps({"day": str(DAY), "exported_at": 5}))
    return TestClient(create_app(Settings(data_dir=tmp_path), web=tmp_path / "dist"))


def rows(client, path):
    answer = client.get(f"/api/replay/{path}")
    assert answer.status_code == 200
    return pa.ipc.open_stream(answer.content).read_all().to_pylist()


def test_second_zero_is_noon_less_12_hours():
    assert day_start(DAY) == datetime(2026, 12, 17, 6)
    # The clocks go back on this day, so its midnight was an hour before second 0.
    assert day_start(date(2026, 11, 1)).replace(tzinfo=UTC) == datetime(2026, 11, 1, 6, tzinfo=UTC)


def test_a_bus_stays_until_its_next_ping_and_no_longer_than_its_run_explains(client):
    shown = {(r["vid"], r["s"] - NINE): r["shown_s"] for r in rows(client, f"pings/{DAY}")}

    assert shown == {
        ("7", 0): 30,
        ("7", 30): 570,  # The run goes on, so the bus is quiet and not gone.
        ("7", 600): 30,
        ("7", 630): 40,  # Its next run starts before the 120 s are up.
        ("7", 670): 30,
        ("7", 700): 900,  # The run's last ping is 5,000 ft short of the end.
        ("8", 0): 120,  # No pattern says how much is left.
    }


def test_the_delay_is_the_last_departures_and_a_withdrawn_label_has_none(client):
    delays = [r["delay_s"] for r in rows(client, f"pings/{DAY}?rt=9")]

    assert delays == [None, 60, 60, 300]


def test_the_timeline_counts_the_buses_as_the_map_draws_them(client):
    found = client.get(f"/api/replay/timeline/{DAY}").json()

    assert (found["from"], found["to"], found["step"]) == (NINE, NINE + 700, 20)
    # Bus 7 is silent from two minutes after its ping at 30 s until its next at 600 s.
    assert found["reporting"] == [2] * 6 + [1] * 2 + [0] * 22 + [1] * 6
    assert found["quiet"] == [0] * 8 + [1] * 22 + [0] * 6
    # A route's own timeline covers the same span.
    alone = client.get(f"/api/replay/timeline/{DAY}?rt=20").json()
    assert alone["reporting"] == [1] * 6 + [0] * 30


def test_a_stretch_brings_the_pings_it_needs_from_either_side(client):
    got = [(r["vid"], r["s"] - NINE) for r in rows(client, f"pings/{DAY}?from_s={NINE + 910}&to_s={NINE + 3600}")]
    before = [(r["vid"], r["s"] - NINE) for r in rows(client, f"pings/{DAY}?from_s={NINE - 3600}&to_s={NINE}")]

    assert got == [("7", 30), ("7", 600), ("7", 630), ("7", 670), ("7", 700)]
    assert before == [("7", 0), ("7", 30), ("8", 0)]


def test_each_run_far_off_its_line_is_listed_once_at_its_farthest_kept_ping(client, tmp_path):
    path = tmp_path / f"day={DAY}" / "pings.parquet"
    errors = pl.Series("place_error_ft", [1500.0, 2000.0, 3000.0, 0.0, 9000.0, 0.0, 9000.0])
    verdicts = pl.Series("verdict", ["kept", "kept", "kept", "kept", "too_fast", "kept", "kept"])
    write_parquet(pl.read_parquet(path).with_columns(errors, verdicts), path)

    found = client.get(f"/api/replay/far/{DAY}").json()

    assert [(r["vid"], r["stst"], r["s"] - NINE, r["place_error_ft"]) for r in found] == [
        ("8", 1, 0, 9000),
        ("7", 1, 600, 3000),
    ]
    assert [r["vid"] for r in client.get(f"/api/replay/far/{DAY}?rt=9").json()] == ["7"]


def test_pings_are_filtered_by_routes_pattern_or_run(client):
    def found(query):
        return sorted({(r["vid"], r["stst"]) for r in rows(client, f"pings/{DAY}?{query}")})

    assert found("rt=9,20") == [("7", 1), ("8", 1)]
    assert found("pid=1") == [("7", 1), ("7", 2)]
    assert found("vid=7&stst=2") == [("7", 2)]
    assert rows(client, f"pings/{DAY}?rt=none") == []


def test_a_ping_names_its_pattern_and_line_and_places_are_in_millionths_of_a_degree(client):
    ping = rows(client, f"pings/{DAY}?rt=9")[0]
    line = rows(client, f"lines/{DAY}?rt=9")

    assert (ping["lat_e6"], ping["lon_e6"], ping["place_error_ft"]) == (41_880_000, -87_630_000, 12)
    assert ping["pid"] == 1
    assert [(p["line"], p["pdist"], p["stpid"]) for p in line] == [(ping["line"], 0, "A"), (ping["line"], 9000, None)]
    assert rows(client, f"lines/{DAY}?rt=20") == []
    assert client.get("/api/replay/timeline/2026-12-18").status_code == 404
