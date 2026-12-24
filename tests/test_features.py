"""Tests for chicago_streets.features: the as-of join, each feature's rows, and that none knows the future."""

import uuid
from datetime import date, datetime, timedelta

import polars as pl
import psycopg
import pytest
from conftest import polled, vehicle
from polars.testing import assert_frame_equal

from chicago_streets.features import join, recent_speed
from chicago_streets.features.feature import Feature, as_of
from chicago_streets.features.join import FEATURES, with_features
from chicago_streets.ingest.bus_tracker import writer

DAY = date(2026, 11, 20)
T0 = datetime(2026, 11, 20, 14)  # 08:00 in Chicago.


def at(minutes=0, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


def ping(minutes, pdist, *, lag_s=14, vid="1", rt="22", stst=28800, pid=5432, stsd=DAY):
    """One ping made `minutes` after T0 and committed `lag_s` later."""
    tmstmp = at(minutes)
    known_at = tmstmp + timedelta(seconds=lag_s)
    return {
        "vid": vid, "rt": rt, "stsd": stsd, "stst": stst, "pid": pid, "pdist": pdist, "tmstmp": tmstmp,
        "known_at": known_at,
    }  # fmt: skip


def speeds(*pings):
    return recent_speed.rows(pl.DataFrame(pings)).sort("known_at")["recent_fps"].to_list()


# No feature knows the future

# Late pings in the middle and at the start of a window, two pings committed together, a second run, and a ping of
# the service day before.
PINGS = pl.DataFrame(
    [
        ping(0, 600),
        ping(2, 2000),
        ping(1, 900, lag_s=150),
        ping(4, 5000),
        ping(5, 6000, lag_s=60),
        ping(6, 6500, lag_s=0),
        ping(8, 0, stst=30000),
        ping(9, 900, stst=30000),
        ping(11, 3000, stst=30000),
        ping(3, 700, vid="2", rt="9"),
        ping(7, 2500, vid="2", rt="9"),
        ping(9, 3000, vid="2", rt="9", lag_s=90_000),
        ping(2, 2000, vid="4"),
        ping(1, 600, vid="4", lag_s=200),
        ping(3, 3000, vid="4"),
        ping(5, 4000, vid="3", stsd=DAY - timedelta(days=1)),
    ]
)
# Each feature's `rows`, by name. A feature that isn't here fails the first test below.
ROWS = {"recent_speed": recent_speed.rows}


def test_every_feature_is_checked_for_knowing_the_future():
    assert set(ROWS) == {feature.name for feature in FEATURES}


@pytest.mark.parametrize("name", ROWS)
def test_the_rows_known_at_a_time_are_the_same_without_the_pings_committed_after_it(name):
    rows = ROWS[name]
    everything = rows(PINGS)
    assert everything.height > 0
    for t in sorted({*PINGS["known_at"], *everything["known_at"]}):
        known = pl.col("known_at") <= t
        then = rows(PINGS.filter(known)).filter(known)
        assert_frame_equal(then, everything.filter(known), check_row_order=False)


# as_of


def test_an_ask_gets_the_newest_row_known_by_then_and_null_when_there_is_none_or_it_is_too_old():
    feature = Feature(
        name="x", key=("vid",), values=("x",), max_age=timedelta(minutes=10), load=lambda *_: pl.DataFrame()
    )
    rows = pl.DataFrame({"vid": ["1", "1", "2"], "x": [2, 1, 9], "known_at": [at(5), at(1), at(1)]})
    asks = pl.DataFrame({"vid": ["1"] * 5, "made_at": [at(16), at(5), at(4), at(0), at(15)], "n": range(5)})

    joined = as_of(asks, rows, feature)

    assert joined.columns == ["vid", "made_at", "n", "x"]
    assert joined["n"].to_list() == [0, 1, 2, 3, 4]
    assert joined["x"].to_list() == [None, 2, 1, None, 2]


# recent_speed


def test_the_speed_is_over_the_last_10_minutes():
    assert speeds(ping(0, 1000), ping(5, 4000), ping(11, 4720)) == [None, 10.0, 2.0]


def test_time_at_the_terminal_does_not_count():
    assert speeds(ping(0, 0), ping(4, 80), ping(5, 600), ping(6, 1200)) == [None, None, None, 10.0]


def test_a_new_run_starts_with_no_speed():
    assert speeds(ping(0, 1000), ping(1, 1600), ping(2, 0, stst=30000)) == [None, 10.0, None]


def test_a_bus_standing_still_or_going_backward_has_speed_0():
    assert speeds(ping(0, 1000), ping(1, 1000), ping(2, 900)) == [None, 0.0, 0.0]


def test_a_ping_committed_after_a_newer_one_or_over_10_minutes_late_gives_no_row():
    assert speeds(ping(0, 1000), ping(2, 2200), ping(1, 9000, lag_s=120)) == [None, 10.0]
    assert speeds(ping(0, 1000, lag_s=601)) == []


# with_features


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


def store(conn, minutes, pdist, *, vid="8123", lag_s=14):
    """A ping stored as the writer stores it, made `minutes` after T0 and committed `lag_s` later."""
    local = at(minutes) - timedelta(hours=6)  # CST.
    record = vehicle(vid=vid, pdist=pdist, tmstmp=f"{local:%Y%m%d %H:%M:%S}")
    writer.write_request(conn, polled(record, poll_id=uuid.uuid4()))
    conn.execute(
        "UPDATE positions SET inserted_at = %s WHERE vid = %s AND tmstmp = %s",
        (at(minutes, lag_s), vid, at(minutes)),
    )


def test_a_training_set_and_a_live_request_get_the_same_values(database, conn):
    for minutes, pdist in ((0, 1000), (1, 1600), (2, 2800), (3, 9000)):
        store(conn, minutes, pdist)
    moments = [at(1), at(1, 30), at(2, 30), at(20)]
    asks = pl.DataFrame({"vid": "8123", "rt": "22", "made_at": moments})

    features = [recent_speed.FEATURE]
    together = with_features(database, asks, features)
    alone = pl.concat(with_features(database, asks[n], features) for n in range(asks.height))

    assert together["recent_fps"].to_list() == [None, 10.0, 15.0, None]
    assert together.equals(alone)


def test_only_the_features_asked_for_are_loaded_and_joined_in_the_order_given(monkeypatch):
    loaded = []

    def constant(name, key):
        def load(*_):
            loaded.append(name)
            return pl.DataFrame({key: ["a"], name: [1], "known_at": [at(0)]})

        return Feature(name=name, key=(key,), values=(name,), max_age=timedelta(minutes=10), load=load)

    x, y, unasked = constant("x", "line"), constant("y", "station"), constant("z", "vid")
    monkeypatch.setattr(join, "FEATURES", (x, y, unasked))
    # No `vid`: an ask has only the keys of the features asked for.
    asks = pl.DataFrame({"line": ["a"], "station": ["a"], "made_at": [at(1)]})

    joined = with_features("postgresql://unused", asks, [y, x])

    assert loaded == ["y", "x"]
    assert joined.columns == ["line", "station", "made_at", "y", "x"]
    assert joined.select("y", "x").rows() == [(1, 1)]


def test_no_asks_is_an_error():
    with pytest.raises(ValueError, match="no asks"):
        with_features("postgresql://unused", pl.DataFrame(schema={"made_at": pl.Datetime("us")}), FEATURES)
