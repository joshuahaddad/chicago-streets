"""The shared endpoints on a small exported folder made here, their 404s, the flags file and Arrow answers."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import VIEWS, create_app
from chicago_streets_explorer.export.day import LABEL_COLUMNS, PING_COLUMNS, RUN, summarise_runs, write_parquet
from chicago_streets_explorer.export.judge import judge
from chicago_streets_explorer.lines import fill_points, lines, place_errors
from chicago_streets_explorer.responses import arrow_response, json_rows
from chicago_streets_explorer.settings import Settings
from explorer_tests.made_up import PATTERNS, T0, V1, VERSIONS
from explorer_tests.test_export import RUNS, frame

DAY = date(2026, 12, 17)
V2 = datetime(2026, 12, 20)


def ms(at):
    return int(at.replace(tzinfo=UTC).timestamp() * 1000)


def pattern_files(folder):
    """Patterns 1 and 2, and a second version of 1 without its last stop. Returns the filled-in points."""
    rows = [
        {"pid": pid, "version": version, "seq": s.seq, "typ": "S", "stpid": s.stpid, "stpnm": f"Stop {s.stpid}"}
        | {"lat": s.lat, "lon": s.lon, "pdist": s.pdist, "ln": 9000.0}
        for (pid, version), stops in (PATTERNS | {(1, V2): PATTERNS[1, V1][:-1]}).items()
        for s in stops
    ]
    us = pl.Datetime("us")
    points = fill_points(pl.DataFrame(rows, schema_overrides={"version": us}))
    versions = points.select("pid", "version", pl.lit("Eastbound").alias("rtdir"), "ln").unique()
    write_parquet(versions, folder / "pattern_versions.parquet")
    write_parquet(points.drop("ln"), folder / "pattern_points.parquet")
    return points


@pytest.fixture
def data(tmp_path):
    """A data folder with 2026-12-17 exported: vehicle 7 on route 9 and vehicle 8 on route X9."""
    points = pattern_files(tmp_path)
    day = tmp_path / f"day={DAY}"
    day.mkdir()
    judged = judge(frame(RUNS), VERSIONS, PATTERNS)
    route = pl.when(pl.col("vid") == "7").then(pl.lit("9")).otherwise(pl.lit("X9")).alias("rt")
    pings = judged.pings.with_columns(
        route,
        (pl.col("tmstmp").diff().over(RUN).dt.total_milliseconds() / 1000).alias("gap_s"),
        place_errors(judged.pings, lines(points)),
        *[pl.lit(None).alias(name) for name in ("hdg", "dly", "des", "tablockid")],
    ).select(PING_COLUMNS)
    labels = judged.events.with_columns(
        route,
        pl.lit(None).alias("pattern_gap_s"),
        pl.lit(False).alias("pattern_backfilled"),
        pl.col("departed_at").alias("known_at"),
        (pl.col("vid") == "7").and_(pl.col("stpid") == "S3").alias("withdrawn"),
        pl.col("departed_at").alias("scheduled_at"),
        pl.lit(60.0).alias("delay_s"),
    ).select(LABEL_COLUMNS)
    trips = pl.DataFrame([("7", 32_400, "t", "f")], schema=[*RUN, "trip_id", "feed_id"], orient="row")
    runs = summarise_runs(pings, labels, judged.runs, trips.cast({"stst": pl.Int32}))
    for name, rows in {"pings": pings, "labels": labels, "runs": runs}.items():
        write_parquet(rows, day / f"{name}.parquet")
    manifest = {
        "day": str(DAY),
        "rows": {"pings": 9, "labels": 5, "runs": 3},
        "routes": 2,
        "checks_ok": True,
        "exported_at": 5,
    }
    (day / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "day=2026-12-18").mkdir()  # An export that never finished.
    return tmp_path


@pytest.fixture
def client(data, tmp_path):
    return TestClient(create_app(Settings(data_dir=data), web=tmp_path / "dist"))


def test_only_finished_days_are_listed(client):
    assert client.get("/api/days").json() == [
        {"day": "2026-12-17", "runs": 3, "pings": 9, "labels": 5, "routes": 2, "checks_ok": True, "exported_at": 5}
    ]


def test_a_days_routes_have_their_runs_and_patterns(client):
    assert client.get("/api/days/2026-12-17/routes").json() == [
        {"rt": "9", "runs": 2, "pids": [1, 99]},
        {"rt": "X9", "runs": 1, "pids": [1, 2]},
    ]


def test_runs_are_filtered_by_route_pattern_and_vehicle_and_need_one_of_them(client):
    def found(query):
        return [(r["vid"], r["stst"]) for r in client.get(f"/api/days/2026-12-17/runs?{query}").json()]

    assert found("rt=9") == [("7", 32_400), ("7", 90_000)]
    assert found("pid=1") == [("7", 32_400), ("8", 32_400)]
    assert found("pid=1&vid=8") == [("8", 32_400)]
    assert client.get("/api/days/2026-12-17/runs").status_code == 422


def test_a_run_row_sums_up_its_pings_and_labels(client):
    row = client.get("/api/days/2026-12-17/runs?vid=7").json()[0]

    assert (row["pings"], row["backward"], row["no_pattern"], row["max_gap_s"]) == (4, 1, 0, 30.0)
    assert (row["stops_expected"], row["stops_labelled"], row["withdrawn"]) == (5, 2, 1)
    assert (row["trip_id"], row["first_ping"], row["last_ping"]) == ("t", ms(T0), ms(T0) + 90_000)
    assert row["max_place_error_ft"] == pytest.approx(0, abs=0.1)


def test_a_run_on_two_routes_is_one_row_found_by_either(client, data):
    path = data / f"day={DAY}" / "runs.parquet"
    two = pl.when(pl.col("vid") == "8").then(pl.lit(["X9", "10"])).otherwise(pl.col("rts")).alias("rts")
    write_parquet(pl.read_parquet(path).with_columns(two), path)

    for rt in ("X9", "10"):
        assert [r["vid"] for r in client.get(f"/api/days/2026-12-17/runs?rt={rt}").json()] == ["8"]
    # Its patterns could be either route's, so they aren't listed under one.
    assert client.get("/api/days/2026-12-17/routes").json()[1] == {"rt": "X9", "runs": 1, "pids": []}


def test_a_pattern_is_its_newest_version_unless_one_is_named(client):
    newest = client.get("/api/patterns/1").json()
    first = client.get(f"/api/patterns/1?version={ms(V1)}").json()

    assert newest["versions"] == [ms(V1), ms(V2)]
    assert (newest["version"], len(newest["points"])) == (ms(V2), 4)
    assert (first["version"], len(first["points"])) == (ms(V1), 5)
    assert first["points"][1]["stpnm"] == "Stop S2"


def test_run_details_name_the_first_and_last_stop_across_a_pid_change(client):
    found = client.get("/api/details/run/2026-12-17/8/32400").json()

    assert (found["rt"], found["pids"], found["rtdir"]) == ("X9", [1, 2], "Eastbound")
    assert (found["first_stop"], found["last_stop"]) == ("Stop S1", "Stop D4")
    unknown = client.get("/api/details/run/2026-12-17/7/90000").json()
    assert (unknown["first_stop"], unknown["no_pattern"]) == (None, 1)


def test_stop_details_leave_withdrawn_labels_out(client):
    assert client.get("/api/details/stop/S3").json()["labels"] is None
    found = client.get("/api/details/stop/S3?day=2026-12-17").json()

    assert (found["labels"], found["routes"]) == (0, ["9", "X9"])
    shared = client.get("/api/details/stop/S2?day=2026-12-17").json()
    assert (shared["labels"], shared["median_delay_s"], shared["long_bracket_share"]) == (2, 60.0, 0.0)
    assert sorted(shared["patterns"]) == [1, 2]


def test_pattern_details_use_the_version_the_day_ran_on(client):
    found = client.get("/api/details/pattern/1?day=2026-12-17").json()

    assert (found["version"], found["stops"], found["runs"], found["rt"]) == (ms(V1), 5, 2, "9")
    assert found["coverage"] == pytest.approx((2 + 3) / (5 + 4))
    assert client.get("/api/details/pattern/1").json()["stops"] == 4


@pytest.mark.parametrize(
    "path",
    [
        "days/2026-12-18/routes",
        "days/2026-12-12/runs?rt=9",
        "patterns/3",
        "patterns/1?version=1",
        "details/run/2026-12-17/7/1",
        "details/run/2026-12-12/7/32400",
        "details/stop/nowhere",
        "details/stop/S2?day=2026-12-12",
        "details/pattern/3",
        "nothing/here",
    ],
)
def test_a_missing_thing_is_a_404_that_says_what(client, path):
    answer = client.get(f"/api/{path}")

    assert answer.status_code == 404
    assert answer.json()["detail"]


def test_every_view_has_its_own_router():
    assert [v.router.prefix for v in VIEWS] == [
        f"/api/{name}" for name in ("replay", "run", "timespace", "compare", "health", "live", "flags")
    ]


def test_the_built_front_end_answers_its_own_routes_and_nothing_outside_it(client, tmp_path):
    assert client.get("/replay").status_code == 404
    web = tmp_path / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("shell")
    (web / "assets" / "a.js").write_text("script")
    (tmp_path / "private").write_text("not to be served")

    assert client.get("/").text == client.get("/run/2026-12-17/7/32400").text == "shell"
    assert client.get("/assets/a.js").text == "script"
    assert client.get("/..%2fprivate").text == "shell"
    assert client.get("/api/nope").status_code == 404


def flag(note="", url="/run/2026-12-17/7/32400"):
    return {"kind": "bad label", "note": note, "url": url, "target": {"type": "run", "id": "2026-12-17/7/32400"}}


def test_a_flag_is_stored_listed_and_deleted(client):
    made = client.post("/api/flags", json=flag(note="late\u2028and\nlong", url="http://host:1/replay?day=2026-12-17"))

    assert made.status_code == 201
    assert made.json()["url"] == "/replay?day=2026-12-17"  # It opens on any host.
    assert client.get("/api/flags").json() == [made.json()]
    assert client.delete(f"/api/flags/{made.json()['id']}").status_code == 204
    assert client.delete(f"/api/flags/{made.json()['id']}").status_code == 404
    assert client.get("/api/flags").json() == []


@pytest.mark.parametrize("url", ["javascript:alert(1)", "//elsewhere", "run"])
def test_a_flags_url_must_be_a_path(client, url):
    stored = client.post("/api/flags", json=flag(url=url))

    assert stored.status_code == 422 or stored.json()["url"].startswith("/")
    assert "elsewhere" not in stored.json().get("url", "")


def test_flags_added_and_deleted_together_are_all_kept(client):
    old = [client.post("/api/flags", json=flag()).json()["id"] for _ in range(20)]
    with ThreadPoolExecutor(16) as pool:
        added = [pool.submit(client.post, "/api/flags", json=flag(note=str(i))) for i in range(40)]
        deleted = [pool.submit(client.delete, f"/api/flags/{i}") for i in old]
        assert {a.result().status_code for a in added} == {201}
        assert {d.result().status_code for d in deleted} == {204}

    assert {f["note"] for f in client.get("/api/flags").json()} == {str(i) for i in range(40)}


def test_arrow_answers_hold_plain_numbers_and_one_batch():
    rows = pl.DataFrame({"at": [T0, None], "day": [DAY, DAY], "n": [1, 2], "rt": ["9", "X9"], "ok": [True, None]})
    rows = pl.concat([rows, rows.with_columns(pl.col("at") + timedelta(seconds=1))])

    table = pa.ipc.open_stream(arrow_response(rows).body)
    batches = list(table)

    assert len(batches) == 1
    types = {f.name: str(f.type) for f in table.schema}
    text = "dictionary<values=string, indices=int32, ordered=0>"
    assert types == {"at": "double", "day": text, "n": "int32", "rt": text, "ok": "bool"}
    assert batches[0].to_pydict()["at"] == [ms(T0), None, ms(T0) + 1000, None]
    assert json_rows(rows)[0] == {"at": ms(T0), "day": "2026-12-17", "n": 1, "rt": "9", "ok": True}
