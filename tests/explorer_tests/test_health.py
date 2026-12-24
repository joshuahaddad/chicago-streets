"""The Health endpoints on small made-up days: their counts, what is normal, and the summaries kept on disk."""

import json
from datetime import date, datetime, timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.views.health import MEASURES, SHAPES

THURSDAY, FRIDAY, SATURDAY, MONDAY = (date(2026, 12, n) for n in (17, 18, 19, 21))
MS = pl.Datetime("ms")


def at(day, hour, minute=0):
    """A clock time in Chicago on `day`, as naive UTC. Hour 25 is 01:00 the next day."""
    return datetime(day.year, day.month, day.day, 6) + timedelta(hours=hour, minutes=minute)


def ping(day, vid, hour, minute=0, *, rt="9", stst=32_400, verdict="kept", gap=30.0, place=10.0):
    return {"rt": rt, "vid": vid, "stst": stst, "tmstmp": at(day, hour, minute), "verdict": verdict} | {
        "gap_s": gap,
        "speed_mph": 12.0,
        "place_error_ft": place,
    }


def label(
    day, vid, hour, *, rt="9", stst=32_400, bracket=30.0, delay=60.0, withdrawn=False, known=None, unchecked=None
):
    return {"rt": rt, "vid": vid, "stst": stst, "departed_at": at(day, hour), "bracket_s": bracket} | {
        "delay_s": delay,
        "withdrawn": withdrawn,
        "known_at": known or at(day, hour),
        "pattern_gap_s": unchecked,
    }


def run(day, vid, *, rt="9", stst=32_400, trip="t", expected=10, labelled=10):
    return {"rt": rt, "vid": vid, "stst": stst, "trip_id": trip, "pings": 5} | {
        "first_ping": at(day, stst // 3600, 5),
        "last_ping": at(day, stst // 3600, 40),
        "stops_expected": expected,
        "stops_labelled": labelled,
    }


def trip(day, trip_id, *, rt="9", stst=32_400, maybe=False, heard=50):
    return {"rt": rt, "trip_id": trip_id, "pid": 1, "stst": stst, "starts_at": at(day, stst // 3600), "stops": 10} | {
        "maybe_run": maybe,
        "route_pings": heard,
    }


TYPES = {
    "stst": pl.Int32,
    "tmstmp": MS,
    "departed_at": MS,
    "known_at": MS,
    "first_ping": MS,
    "last_ping": MS,
    "starts_at": MS,
    "delay_s": pl.Float64,
    "pattern_gap_s": pl.Float64,
    "trip_id": pl.String,
    "gap_s": pl.Float64,
}


def export(folder, day, *, pings, labels, runs, missing=(), exported_at=1):
    target = folder / f"day={day}"
    target.mkdir(exist_ok=True)
    empty = pl.DataFrame([trip(day, "x")]).clear()
    for name, rows in {"pings": pings, "labels": labels, "runs": runs, "missing_trips": missing}.items():
        frame = pl.DataFrame(list(rows)) if rows else empty
        frame.cast({c: t for c, t in TYPES.items() if c in frame.columns}).write_parquet(target / f"{name}.parquet")
    (target / "manifest.json").write_text(json.dumps({"day": str(day), "exported_at": exported_at}))


def ordinary(day, *, pings=4):
    return {
        "pings": [ping(day, "1", 9, n) for n in range(pings)],
        "labels": [label(day, "1", 9)],
        "runs": [run(day, "1")],
    }


@pytest.fixture
def data(tmp_path):
    """Two ordinary days, and a Saturday with one of each fault. Sunday isn't exported."""
    export(tmp_path, THURSDAY, **ordinary(THURSDAY))
    export(tmp_path, MONDAY, **ordinary(MONDAY, pings=8))
    day = SATURDAY
    export(
        tmp_path,
        day,
        pings=[
            ping(day, "1", 9, 0, gap=None),
            ping(day, "1", 9, 20, gap=1200.0, place=900.0),
            ping(day, "1", 9, 21, verdict="stale", place=9000.0),
            ping(day, "2", 10, 0, rt="X9", stst=36_000, verdict="before_start"),
        ],
        labels=[
            label(day, "1", 9, bracket=1200.0, delay=-1000.0),
            label(day, "1", 9, bracket=130.0, delay=None, unchecked=9000.0),
            label(day, "1", 9, withdrawn=True, known=at(day, 25), bracket=5000.0, delay=9999.0),
            label(day, "2", 10, rt="X9", stst=36_000, delay=2000.0, unchecked=100.0),
        ],
        runs=[
            run(day, "1", expected=10, labelled=7),
            run(day, "2", rt="X9", stst=36_000, trip=None, expected=None, labelled=1),
        ],
        missing=[
            trip(day, "heard"),
            trip(day, "silent", heard=0),
            trip(day, "maybe", rt="X9", stst=36_060, maybe=True),
        ],
    )
    return tmp_path


@pytest.fixture
def client(data):
    return TestClient(create_app(Settings(data_dir=data)))


def cell(client, measure, column, *, by="day-hour", row=str(SATURDAY), **query):
    found = client.get("/api/health/grid", params={"measure": measure, "by": by, **query}).json()["cells"]
    return next((c["bad"], c["of"]) for c in found if (c["row"], c["column"]) == (row, column))


@pytest.mark.parametrize(
    ("measure", "hour", "expected"),
    [
        ("no_label", "9", (3, 10)),
        ("bracket_120", "9", (2, 2)),  # The withdrawn one isn't a departure any more.
        ("bracket_600", "9", (1, 2)),
        ("withdrawn", "25", (1, 1)),  # Filed when it was withdrawn, not when it left.
        ("pattern_gap", "9", (1, 1)),
        ("delay_far", "9", (1, 1)),
        ("no_trip", "10", (1, 1)),
        ("missing", "9", (2, 3)),
        ("missing_heard", "9", (1, 3)),
        ("missing_silent", "9", (1, 3)),
        ("missing_maybe", "10", (1, 1)),
        ("silence", "9", (1200, 1260)),  # With the 30 s from 09:59:30 to X9's ping.
        ("dropped", "9", (1, 3)),
        ("dropped", "10", (0, 1)),  # Waiting at the first stop isn't a fault.
        ("dropped_before_start", "10", (1, 1)),
        ("place", "9", (1, 2)),  # Only kept pings: the stale one is known to be off.
    ],
)
def test_a_cell_counts_its_bad_part_and_its_whole(client, measure, hour, expected):
    assert cell(client, measure, hour) == expected


@pytest.mark.parametrize("measure", [m for m in MEASURES if m != "pings"])
def test_a_cell_counts_what_its_list_holds(client, measure):
    grid = client.get("/api/health/grid", params={"measure": measure, "by": "route-hour", "day": str(SATURDAY)})

    for c in grid.json()["cells"]:
        query = {"measure": measure, "day": str(SATURDAY), "rt": c["row"]} | (
            {"hour": c["column"]} if c["column"] else {}
        )
        behind = client.get("/api/health/runs", params=query).json()
        counted = behind["total"] if measure.startswith("missing") else sum(r["bad"] for r in behind["rows"])
        assert counted == (c["bad"] or 0)


def test_the_days_between_are_listed_and_marked(client):
    found = client.get("/api/health/overview").json()

    assert [(d["day"][-2:], d["kind"], d["exported"]) for d in found["days"]] == [
        ("17", "weekday", True),
        ("18", "weekday", False),
        ("19", "Saturday", True),
        ("20", "Sunday", False),
        ("21", "weekday", True),
    ]
    on_x9 = client.get("/api/health/overview?rt=X9").json()["figures"]
    assert {f["day"] for f in on_x9} == {str(SATURDAY)}


def test_pings_are_set_against_the_other_days_of_the_kind(client, data):
    assert cell(client, "pings", "9", row=str(THURSDAY)) == (4, 8)
    assert cell(client, "pings", "9", row=str(MONDAY)) == (8, 4)
    assert cell(client, "pings", "9") == (3, None)  # The only Saturday.

    # An hour nothing was heard in is none of what is normal, and not missing from its own day.
    export(data, FRIDAY, **ordinary(FRIDAY) | {"pings": [ping(FRIDAY, "1", 11)]})
    assert cell(client, "pings", "9", row=str(FRIDAY)) == (0, 6)
    assert cell(client, "pings", "9", row=str(THURSDAY)) == (4, 8)
    assert cell(client, "pings", None, row=str(FRIDAY)) == (1, 6)


def test_a_route_with_many_bad_runs_is_worse_than_one_with_few(client, data):
    runs = [run(MONDAY, str(n), trip=None if n < 40 else "t", stst=30_000 + n) for n in range(50)]
    few = [run(MONDAY, "few", rt="1", trip=None), run(MONDAY, "none", rt="2")]
    export(data, MONDAY, **ordinary(MONDAY) | {"runs": runs + few}, exported_at=2)

    found = client.get(f"/api/health/grid?measure=no_trip&by=route-hour&day={MONDAY}").json()
    assert found["rows"] == ["9", "1", "2"]


def test_a_run_is_listed_with_its_worst_value_and_when(client):
    found = client.get(f"/api/health/runs?measure=bracket_120&day={SATURDAY}").json()

    when = int((at(SATURDAY, 9) - datetime(1970, 1, 1)).total_seconds() * 1000)
    assert found == {
        "measure": "bracket_120",
        "total": 1,
        "rows": [{"rt": "9", "vid": "1", "stst": 32_400, "bad": 2, "of": 2, "worst": 1200, "at": when}],
    }


def ms(when):
    return int((when - datetime(1970, 1, 1)).total_seconds() * 1000)


def test_a_withdrawn_label_is_replayed_from_its_departure(client):
    # It was withdrawn at 25:00, long after the bus had gone.
    [row] = client.get(f"/api/health/runs?measure=withdrawn&day={SATURDAY}").json()["rows"]
    assert row["at"] == ms(at(SATURDAY, 9))


def test_a_missing_trip_is_listed_with_the_run_that_may_have_been_it(client):
    rows = client.get(f"/api/health/runs?measure=missing&day={SATURDAY}").json()["rows"]

    assert [(r["trip_id"], r["vid"], r["run_stst"]) for r in rows] == [
        ("heard", None, None),
        ("silent", None, None),
        ("maybe", "2", 36_000),
    ]
    # Due at 10:00, which is before that run's first ping.
    assert [r["at"] for r in rows] == [ms(at(SATURDAY, 9)), ms(at(SATURDAY, 9)), ms(at(SATURDAY, 10, 5))]


def test_a_shape_counts_each_value_once_and_names_the_ends(client):
    found = client.get(f"/api/health/shape?name=delay&day={SATURDAY}").json()

    edges = [None, *found["edges"], None]
    filled = {(edges[n], edges[n + 1]): b["count"] for n, b in enumerate(found["bins"]) if b["count"]}
    assert filled == {(-1800, -900): 1, (1800, 3600): 1}
    assert (found["count"], found["without"]) == (2, 2)  # No schedule, and withdrawn.
    assert (found["least"]["value"], found["most"]["vid"]) == (-1000, "2")
    assert {b["usual"] for b in found["bins"]} == {None}


@pytest.mark.parametrize("name", SHAPES)
def test_every_shape_answers_for_a_day_and_a_route(client, name):
    for query in ("", "&rt=9", "&rt=none"):
        found = client.get(f"/api/health/shape?name={name}&day={THURSDAY}{query}").json()
        assert sum(b["count"] for b in found["bins"]) == found["count"]


def test_a_new_export_is_summed_up_again_and_the_old_summary_removed(client, data):
    assert cell(client, "no_label", "9") == (3, 10)
    kept = len(list((data / "health").iterdir()))

    export(data, SATURDAY, **ordinary(SATURDAY), exported_at=2)

    assert cell(client, "no_label", "9") == (0, 10)
    assert len(list((data / "health").iterdir())) == kept


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("grid?measure=nope&by=day-hour", 404),
        ("grid?measure=no_trip&by=route-hour", 422),
        ("grid?measure=no_trip&by=route-hour&day=2026-12-18", 404),
        ("runs?measure=nope&day=2026-12-19", 404),
        ("runs?measure=no_trip&day=2026-12-18", 404),
        ("shape?name=nope&day=2026-12-19", 404),
    ],
)
def test_what_there_is_none_of_is_said(client, path, status):
    answer = client.get(f"/api/health/{path}")

    assert answer.status_code == status
    assert answer.json()["detail"]


def test_no_day_at_all_is_a_404(tmp_path):
    client = TestClient(create_app(Settings(data_dir=tmp_path)))

    assert client.get("/api/health/overview").status_code == 404
