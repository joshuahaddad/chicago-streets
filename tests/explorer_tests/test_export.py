"""An export's steps after the database reads, and that its checks catch what they are for."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import polars as pl
import pytest

from chicago_streets_explorer.database import read_only_url
from chicago_streets_explorer.export.checks import departures_match, equal_counts, one_verdict_a_ping
from chicago_streets_explorer.export.day import newest_labels
from chicago_streets_explorer.export.judge import judge, judge_day
from explorer_tests.made_up import PATTERNS, T0, V1, VERSIONS, ping

SEEN = {
    "vid": pl.String, "stst": pl.Int32, "stpid": pl.String, "visit": pl.Int16, "seq": pl.Int32, "pid": pl.Int32,
    "version": pl.Datetime("us"), "arrived_at": pl.Datetime("us"), "departed_at": pl.Datetime("us"),
    "bracket_s": pl.Float64, "known_at": pl.Datetime("us"),
}  # fmt: skip


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def frame(runs):
    """Positions as the exporter reads them, from {(vid, stst): pings}."""
    rows = [
        {"vid": vid, "stst": stst, "tmstmp": p.tmstmp, "inserted_at": p.known_at, "pid": p.pid, "pdist": p.pdist}
        | {"lat": p.lat, "lon": p.lon}
        for (vid, stst), pings in runs.items()
        for p in pings
    ]
    times = {"tmstmp": pl.Datetime("us"), "inserted_at": pl.Datetime("us")}
    return pl.DataFrame(rows, schema_overrides={"stst": pl.Int32, "pid": pl.Int32, "pdist": pl.Int32, **times})


RUNS = {
    ("7", 32_400): [ping(0, 0), ping(30, 1100), ping(60, 1000), ping(90, 2100)],
    ("7", 90_000): [ping(600, 0, pid=99)],
    ("8", 32_400): [ping(0, 0), ping(30, 800), ping(60, 600, pid=2), ping(90, 1600, pid=2)],
}


def test_the_days_runs_are_judged_apart_and_in_any_number_of_processes(tmp_path):
    pings = frame(RUNS)

    whole = judge(pings.reverse(), VERSIONS, PATTERNS)
    split = judge_day(pings, VERSIONS, PATTERNS, folder=tmp_path, workers=2)

    assert whole.pings["verdict"].to_list() == ["kept", "kept", "backward", "kept", "no_pattern"] + ["kept"] * 4
    assert whole.runs.rows() == [("7", 32_400, 5), ("7", 90_000, None), ("8", 32_400, 4)]
    assert whole.events.group_by("vid").len().sort("vid").rows() == [("7", 3), ("8", 3)]
    for part in ("pings", "events", "runs"):
        a, b = getattr(whole, part), getattr(split, part)
        assert a.sort(a.columns[:3]).equals(b.sort(b.columns[:3]))


def seen(*rows):
    """`departure_seen` rows from (stop, visit, departed, bracket, known), in seconds from T0."""
    return pl.DataFrame(
        [
            {"vid": "7", "stst": 1, "stpid": stop, "visit": visit, "known_at": at(known), "bracket_s": bracket}
            | ({} if left is None else {"seq": 3, "pid": 1, "version": V1, "departed_at": at(left)})
            for stop, visit, left, bracket, known in rows
        ],
        schema=SEEN,
    )


def test_a_label_is_the_visits_newest_row():
    labels = newest_labels(seen(("A", 1, 10, 30.0, 40), ("A", 1, 12, 20.0, 90), ("A", 2, 300, 25.0, 320)))

    found = labels.sort("visit").select("visit", "departed_at", "bracket_s", "known_at", "withdrawn").rows()
    assert found == [(1, at(12), 20.0, at(90), False), (2, at(300), 25.0, at(320), False)]


def test_a_withdrawn_label_keeps_its_last_departure_and_when_it_was_withdrawn():
    labels = newest_labels(seen(("A", 1, 10, 30.0, 40), ("A", 1, 12, 20.0, 90), ("A", 1, None, None, 500)))

    row = labels.row(0, named=True)
    assert (row["withdrawn"], row["known_at"]) == (True, at(500))
    assert (row["departed_at"], row["bracket_s"], row["seq"], row["pid"]) == (at(12), 20.0, 3, 1)


def test_a_departure_withdrawn_and_seen_again_is_not_withdrawn():
    labels = newest_labels(seen(("A", 1, 10, 30.0, 40), ("A", 1, None, None, 90), ("A", 1, 11, 31.0, 95)))

    assert labels.select("departed_at", "withdrawn").rows() == [(at(11), False)]


def test_the_departure_check_counts_every_kind_of_difference():
    events = seen(("A", 1, 10, 30.0, 0), ("B", 1, 50, 30.0, 0), ("C", 1, 90, 30.0, 0)).drop("known_at")
    labels = seen(("A", 1, 10, 30.0, 0), ("B", 1, 51, 30.0, 0), ("D", 1, 90, 30.0, 0)).drop("known_at")

    assert departures_match(events, events)["ok"]
    check = departures_match(events, labels)

    assert not check["ok"]
    assert check["counts"] == {
        "from_pings": 3, "labels": 3, "equal": 1, "only_from_pings": 1, "only_in_labels": 1, "different_values": 1,
    }  # fmt: skip
    assert "only_in_labels: 7/1 stop D visit 1" in check["examples"]


@pytest.mark.parametrize("verdicts", [["kept", None], ["kept", "dropped"]])
def test_a_ping_with_no_known_verdict_fails(verdicts):
    pings = pl.DataFrame({"vid": ["7", "7"], "tmstmp": [at(0), at(30)], "verdict": verdicts})

    assert not one_verdict_a_ping(pings)["ok"]


def test_a_repeated_ping_and_unequal_counts_fail():
    twice = pl.DataFrame({"vid": ["7", "7"], "tmstmp": [at(0), at(0)], "verdict": ["kept", "kept"]})

    assert not one_verdict_a_ping(twice)["ok"]
    assert equal_counts("n", a=2, b=2)["ok"]
    assert not equal_counts("n", a=2, b=3)["ok"]


def test_a_read_only_url_keeps_its_own_options_and_ends_with_ours():
    url = read_only_url("postgresql://u:p%40ss@db:5432/x?sslmode=disable&options=-c%20jit%3Doff", timeout_s=9)

    parts = urlsplit(url)
    assert parts.netloc == "u:p%40ss@db:5432"
    assert parse_qs(parts.query) == {
        "sslmode": ["disable"],
        "options": ["-c jit=off -c default_transaction_read_only=on -c statement_timeout=9000"],
    }
    with pytest.raises(ValueError, match="postgresql://"):
        read_only_url("host=db password=secret", timeout_s=9)
