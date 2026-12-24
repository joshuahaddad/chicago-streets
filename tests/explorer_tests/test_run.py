"""The Run view's endpoints on small made-up runs: the layout, the reasons in words, and each stop's label."""

import json
import shutil
from datetime import UTC, date, timedelta

import polars as pl
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.export.day import LABEL_COLUMNS, PING_COLUMNS, RUN, summarise_runs, write_parquet
from chicago_streets_explorer.export.judge import judge
from chicago_streets_explorer.lines import fill_points, lines, place_errors
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.views.run import asks
from explorer_tests.made_up import HOME, PATTERNS, T0, V1, VERSIONS, ping, stops
from explorer_tests.test_export import frame

DAY = date(2026, 12, 17)
AWAY = (HOME[0] + 0.02, HOME[1])  # About 7,300 ft north of the first stop.

# Pattern 3 goes by L1 twice. Pattern 4 shares no stop with the others.
LOOP = stops(("L1", 0.0), ("L2", 1000.0), ("L1", 2000.0), ("L3", 3000.0))
ALONE = stops(("A1", 0.0), ("A2", 1000.0))
OWN = {**PATTERNS, (3, V1): LOOP, (4, V1): ALONE}
KNOWN = {**VERSIONS, 3: VERSIONS[1], 4: VERSIONS[1]}

RUNS = {
    # One of each verdict on pattern 1.
    ("7", 1): [
        ping(-300, 0, at=AWAY), ping(-200, 0), ping(0, 0), ping(30, 1100), ping(60, 1000), ping(62, 5000),
        ping(90, 2100), ping(400, 2110, at=AWAY), ping(430, 3100), ping(460, 3200, pid=99),
    ],
    # Leaves pattern 1 for pattern 2 at their shared stop S2.
    ("7", 2): [ping(0, 0), ping(30, 800), ping(60, 600, pid=2), ping(90, 1600, pid=2)],
    ("8", 1): [ping(0, 0, pid=3), ping(40, 1500, pid=3), ping(80, 2500, pid=3), ping(120, 3000, pid=3)],
    # Starts again on a pattern that joins nothing.
    ("8", 2): [ping(0, 0), ping(30, 1100), ping(60, 0, pid=4), ping(90, 1000, pid=4), ping(120, 1100, pid=4)],
    ("9", 1): [ping(0, 500)],
    ("9", 2): [ping(0, 0, pid=99), ping(30, 700, pid=99)],
}  # fmt: skip


def ms(seconds):
    return int(T0.replace(tzinfo=UTC).timestamp() * 1000) + seconds * 1000


@pytest.fixture
def data(tmp_path):
    """2026-12-17 exported with RUNS on route 9, and the same day again as the 18th."""
    us = pl.Datetime("us")
    rows = [
        {"pid": pid, "version": version, "seq": s.seq, "typ": "S", "stpid": s.stpid, "stpnm": f"Stop {s.stpid}"}
        | {"lat": s.lat, "lon": s.lon, "pdist": s.pdist, "ln": 9000.0}
        for (pid, version), on in OWN.items()
        for s in on
    ]
    points = fill_points(pl.DataFrame(rows, schema_overrides={"version": us}))
    versions = points.select("pid", "version", pl.lit("Eastbound").alias("rtdir"), "ln").unique()
    write_parquet(versions, tmp_path / "pattern_versions.parquet")
    write_parquet(points.drop("ln"), tmp_path / "pattern_points.parquet")

    judged = judge(frame(RUNS), KNOWN, OWN)
    route = pl.lit("9").alias("rt")
    pings = judged.pings.with_columns(
        route,
        (pl.col("tmstmp").diff().over(RUN).dt.total_milliseconds() / 1000).alias("gap_s"),
        place_errors(judged.pings, lines(points)),
        *[pl.lit(None).alias(name) for name in ("hdg", "dly", "des", "tablockid")],
    ).select(PING_COLUMNS)
    labels = judged.events.with_columns(
        route,
        pl.lit(3600.0).alias("pattern_gap_s"),
        pl.lit(False).alias("pattern_backfilled"),
        pl.col("departed_at").alias("known_at"),
        pl.lit(False).alias("withdrawn"),
        pl.col("departed_at").alias("scheduled_at"),
        pl.lit(60.0).alias("delay_s"),
    ).select(LABEL_COLUMNS)
    trips = pl.DataFrame([("7", 1, "t", "f")], schema=[*RUN, "trip_id", "feed_id"], orient="row")
    runs = summarise_runs(pings, labels, judged.runs, trips.cast({"stst": pl.Int32}))
    for day in ("2026-12-17", "2026-12-18"):
        folder = tmp_path / f"day={day}"
        folder.mkdir()
        for name, table in {"pings": pings, "labels": labels, "runs": runs}.items():
            write_parquet(table, folder / f"{name}.parquet")
        (folder / "manifest.json").write_text(json.dumps({"day": day}))
    return tmp_path


@pytest.fixture
def client(data, tmp_path):
    return TestClient(create_app(Settings(data_dir=data), web=tmp_path / "dist"))


@pytest.fixture
def get(client):
    def get(run):
        response = client.get(f"/api/run/{DAY}/{run}")
        assert response.status_code == 200
        return response.json()

    return get


def test_every_verdict_is_said_with_the_pings_own_numbers(get):
    pings = get("7/1")["pings"]
    said = {(p["tmstmp"] - ms(0)) // 1000: (p["verdict"], p["why"]) for p in pings}

    assert [verdict for verdict, _ in said.values()] == [
        "off_start", "before_start", "kept", "kept", "backward", "too_fast", "kept", "stale", "kept", "no_pattern",
    ]  # fmt: skip
    assert "the bus was 7,280 ft (1.4 mi) from that stop" in said[-300][1]
    assert said[-200][1] == "Sent 3 min before the trip starts at 09:00:00, when it said 0 ft along."
    assert said[0][1] == "It is the first ping of the trip."
    assert said[30][1] == "It is 1,100 ft on from the last kept ping, 30 s before."
    assert said[60][1] == "It went back 100 ft from the last kept ping, at 09:00:30."
    assert "3,900 ft on from the last kept ping, 32 s before. That is 83 mph, and the most allowed is 70" in said[62][1]
    assert "No stored version of pattern 99 covers 09:07:40" in said[460][1]
    assert "a distance only 10 ft different 5 min after the ping at 09:01:30" in said[400][1]


def test_a_ping_names_the_one_it_was_judged_by(get):
    against = {p["tmstmp"]: p["against"] for p in get("7/1")["pings"]}

    assert against[ms(60)] == ms(30)
    assert against[ms(400)] == ms(90)
    assert against[ms(-300)] is None


def test_patterns_that_share_a_stop_make_one_path(get):
    run = get("7/2")

    # S2 is at 1,000 ft on pattern 1 and at 500 on pattern 2, so pattern 2's zero is at 500 ft.
    assert [(s["pid"], s["offset"], s["track"]) for s in run["stretches"]] == [(1, 0, 0), (2, 500, 0)]
    assert [p["along"] for p in run["pings"]] == [0, 800, 1100, 2100]
    assert run["pings"][2]["why"] == "It is 300 ft on from the last kept ping, 30 s before."
    assert [(s["stpid"], s["pid"], s["along"]) for s in run["stops"]] == [
        ("S1", 1, 0),
        ("S2", 2, 1000),
        ("D3", 2, 2000),
        ("D4", 2, 3000),
    ]


def test_patterns_that_share_none_are_stacked_and_not_joined(get):
    run = get("8/2")

    first, second = run["stretches"]
    assert (first["track"], second["track"]) == (0, 1)
    assert second["offset"] > first["offset"] + first["ln"]
    assert "starts again on pattern 4" in run["pings"][2]["why"]


def test_a_stop_passed_twice_has_a_row_and_a_label_for_each_visit(get):
    visits = [(s["stpid"], s["visit"], s["departed_at"]) for s in get("8/1")["stops"]]

    assert visits == [("L1", 1, ms(0)), ("L2", 1, ms(26) + 666), ("L1", 2, ms(60)), ("L3", 1, None)]


def test_a_bracket_is_the_two_kept_pings_round_the_departure(get):
    stops_ = {s["stpid"]: s for s in get("7/1")["stops"]}

    assert (stops_["S3"]["from_ping"], stops_["S3"]["to_ping"]) == (ms(30), ms(90))
    assert stops_["S3"]["bracket_s"] == 60
    assert (stops_["S5"]["expected"], stops_["S5"]["departed_at"], stops_["S5"]["from_ping"]) == (True, None, None)


def test_a_withdrawn_label_from_other_pings_has_no_bracket_to_draw_and_is_kept_off_the_expected_stops(get, data):
    path = data / f"day={DAY}" / "labels.parquet"
    labels = pl.read_parquet(path)
    mine = (pl.col("vid") == "7") & (pl.col("stst") == 1) & (pl.col("stpid") == "S3")
    changed = labels.with_columns(
        pl.when(mine).then(pl.lit(3000.0)).otherwise("bracket_s").alias("bracket_s"),
        pl.when(mine).then(pl.lit(4, pl.Int16)).otherwise("visit").alias("visit"),
        pl.when(mine).then(pl.lit(True)).otherwise("withdrawn").alias("withdrawn"),
    )
    write_parquet(changed, path)

    last = get("7/1")["stops"][-1]
    assert (last["stpid"], last["visit"], last["expected"], last["withdrawn"]) == ("S3", 4, False, True)
    assert (last["from_ping"], last["along"], last["stpnm"]) == (None, 2000, "Stop S3")


def test_a_run_of_one_ping_and_one_with_no_pattern_are_still_laid_out(get):
    one = get("9/1")
    assert (len(one["pings"]), len(one["stops"]), one["stops"][0]["departed_at"]) == (1, 5, None)

    none = get("9/2")
    assert none["stretches"] == [
        {
            "pid": 99,
            "version": None,
            "track": None,
            "since": ms(0),
            "offset": 0,
            "rtdir": None,
            "ln": None,
            "points": [],
        }
    ]
    assert ([p["along"] for p in none["pings"]], none["stops"]) == ([0, 700], [])


def test_near_gives_the_buss_runs_and_the_trip_on_other_days(client):
    near = client.get(f"/api/run/{DAY}/7/1/near").json()

    assert [(r["vid"], r["stst"]) for r in near["bus"]] == [("7", 1), ("7", 2)]
    # Vehicle 8 at 1 is on another pattern; vehicle 9 at 1 is on the same one.
    assert {(r["day"], r["vid"]) for r in near["trip"]} == {
        (day, vid) for day in ("2026-12-17", "2026-12-18") for vid in ("7", "9")
    }


def test_find_counts_what_was_dropped_and_leaves_out_what_was_only_early(client):
    def found(query):
        response = client.get(f"/api/run/find?day={DAY}{query}")
        return pa.ipc.open_stream(response.content).read_all().to_pylist()

    row = next(r for r in found("&rt=9") if (r["vid"], r["stst"]) == ("7", 1))
    assert (row["dropped"], row["before_start"], row["pids"], row["patterns"]) == (5, 1, "1, 99", 2)
    assert len(found("")) == 6
    assert {r["vid"] for r in found("&pid=3")} == {"8"}
    assert found("&rt=10") == []


def prediction(made, stop, at, typ="A", *, delayed=False):
    """A row of the predictions query: asked `made` seconds after T0, for `at` seconds after it."""
    asked = {"made_at": T0 + timedelta(seconds=made), "cta_at": ms(made - 10)}
    return asked | {"stpid": stop, "at": ms(at), "typ": typ, "feet_away": 500, "delayed": delayed}


def test_predictions_are_one_forecast_a_request():
    rows = [prediction(0, "S1", 60, "D"), prediction(0, "S2", 90, delayed=True), prediction(180, "S2", 200)]

    first, second = asks(rows)
    assert (first["made_at"], first["cta_at"], first["delayed"]) == (ms(0), ms(-10), True)
    assert [(s["stpid"], s["at"], s["kind"]) for s in first["stops"]] == [
        ("S1", ms(60), "departure"),
        ("S2", ms(90), "arrival"),
    ]
    assert (second["delayed"], len(second["stops"])) == (False, 1)


def test_ctas_predictions_need_a_stored_day_and_a_database(client, data, tmp_path):
    early = client.get(f"/api/run/{DAY}/7/1/cta")
    assert (early.status_code, early.json()["detail"]) == (404, "CTA's predictions are stored from 2026-12-19")

    shutil.copytree(data / f"day={DAY}", data / "day=2026-12-19")
    assert client.get("/api/run/2026-12-19/7/9/cta").status_code == 404
    assert "DATABASE_URL isn't set" in client.get("/api/run/2026-12-19/7/1/cta").json()["detail"]

    nowhere = Settings(data_dir=data, database_url="postgresql://someone:hidden@127.0.0.1:1/none")
    unreachable = TestClient(create_app(nowhere, web=tmp_path / "dist")).get("/api/run/2026-12-19/7/1/cta")
    assert (unreachable.status_code, unreachable.json()) == (503, {"detail": "Postgres can't be reached"})


def test_a_run_that_isnt_there_is_a_404(client):
    assert client.get(f"/api/run/{DAY}/7/3").status_code == 404
    assert client.get("/api/run/2026-12-01/7/1/near").status_code == 404
