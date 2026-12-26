"""Tests for chicago_streets.features and the join to them: each feature's rows, and that none knows the future."""

import pkgutil
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import polars as pl
import psycopg
import pytest
from conftest import polled, vehicle
from hamilton import ad_hoc_utils
from polars.testing import assert_frame_equal

from chicago_streets import datasets, features
from chicago_streets.contracts import (
    TIME,
    Contract,
    ContractError,
    Feature,
    contract,
    contract_of,
    contracted,
    declaration_of,
)
from chicago_streets.datasets.pings import pings
from chicago_streets.features.batch import table
from chicago_streets.features.batch.route_speed import route_speed, route_speed_day
from chicago_streets.features.batch.table import REACH, add_day, build_of, newest_day, span
from chicago_streets.features.streaming.recent_speed import recent_speed
from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.join import as_of, with_features
from chicago_streets.labels import labeller
from chicago_streets.pipeline import block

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
    return recent_speed(pl.LazyFrame(pings)).sort("known_at").collect()["recent_fps"].to_list()


# No feature knows the future

# Late pings in the middle and at the start of a window, two pings committed together, a second run, a ping of the
# service day before, and a row that needs a ping committed almost 20 minutes before it.
PINGS = pl.LazyFrame(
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
        ping(0, 600, vid="5", lag_s=0),
        ping(10, 5000, vid="5", lag_s=590),
    ],
    schema=contract_of(pings).columns,
)
# What each input is here, by its name. A feature that needs one that isn't here fails the test below.
INPUTS = {
    "pings": PINGS,
    "stsd": DAY,
}
FEATURES = contracted(features)
STORED = [feature for feature in FEATURES if build_of(feature)]
WORKED_OUT = [step for step in FEATURES if step not in STORED]


def test_the_features_are_found_one_a_module():
    assert {recent_speed, route_speed_day, route_speed} <= set(FEATURES)
    found = pkgutil.walk_packages(features.__path__, f"{features.__name__}.")
    modules = [info.name for info in found if not info.ispkg and info.name != table.__name__]
    assert sorted(step.__module__ for step in FEATURES if isinstance(contract_of(step), Feature)) == sorted(modules)


@pytest.mark.parametrize("step", FEATURES, ids=lambda step: step.__name__)
def test_a_step_has_the_name_its_module_gives_it(step):
    assert getattr(sys.modules[step.__module__], step.__name__) is step


@pytest.mark.parametrize("step", [*datasets.sources(), *FEATURES], ids=lambda step: step.__name__)
def test_a_source_or_feature_has_a_key_values_and_known_at(step):
    promised = contract_of(step)
    assert promised.key
    assert promised.columns["known_at"] == TIME
    assert {*promised.key, "known_at"} < promised.columns.keys()


def test_every_step_fits_the_sources():
    steps = block(*datasets.sources(), *FEATURES, database_url="postgresql://unused", stsd=DAY)
    steps.compile({"start": at(0), "end": at(1)})


@pytest.mark.parametrize("feature", WORKED_OUT, ids=lambda feature: feature.__name__)
def test_a_row_is_right_when_its_inputs_start_its_reach_before_it(feature):
    rows = rows_of(feature)
    everything, reach = rows(pl.lit(True)), declaration_of(feature).reach
    for t in everything["known_at"].unique():
        then = pl.col("known_at") == t
        assert_frame_equal(
            rows(pl.col("known_at") >= t - reach).filter(then), everything.filter(then), check_row_order=False
        )


def rows_of(feature):
    """A function that gives the feature's rows from the inputs that pass a filter."""
    plan = block(*WORKED_OUT).compile(INPUTS)

    def rows(known):
        inputs = {
            name: value.filter(known) if isinstance(value, pl.LazyFrame) else value for name, value in INPUTS.items()
        }
        return plan.run([feature.__name__], inputs)[feature.__name__]

    return rows


@pytest.mark.parametrize("feature", WORKED_OUT, ids=lambda feature: feature.__name__)
def test_the_rows_known_at_a_time_are_the_same_without_the_inputs_known_after_it(feature):
    rows = rows_of(feature)
    everything = rows(pl.lit(True))
    assert everything.height > 0
    assert everything.schema == contract_of(feature).columns
    # The first time is before any input is known, so an empty table keeps its types too.
    for t in [at(-60 * 24), *sorted({*PINGS.collect()["known_at"], *everything["known_at"]})]:
        known = pl.col("known_at") <= t
        assert_frame_equal(rows(known).filter(known), everything.filter(known), check_row_order=False)


# Contracts


def test_a_key_that_is_not_a_column_is_an_error():
    with pytest.raises(ContractError, match=r"its key has \['rt'\], which its columns don't"):
        Contract(key=("rt",), columns=pl.Schema({"vid": pl.String}))


@pytest.mark.parametrize("known_at", [{}, {"known_at": pl.Datetime("ms")}])
def test_a_feature_with_no_known_at_to_join_on_is_an_error(known_at):
    with pytest.raises(ContractError, match="it has a max_age, so it needs a column 'known_at'"):
        Feature(key=("vid",), columns=pl.Schema({"vid": pl.String, **known_at}), max_age=timedelta(1))


# as_of


def test_an_ask_gets_the_newest_row_known_by_then_and_null_when_there_is_none_or_it_is_too_old():
    columns = {"vid": pl.String, "x": pl.Int64, "known_at": pl.Datetime("us")}
    promised = Feature(key=("vid",), columns=pl.Schema(columns), max_age=timedelta(minutes=10))
    rows = pl.LazyFrame({"vid": ["1", "1", "2"], "x": [2, 1, 9], "known_at": [at(5), at(1), at(1)]})
    asks = pl.DataFrame({"vid": ["1"] * 5, "made_at": [at(16), at(5), at(4), at(0), at(15)], "n": range(5)})

    joined = as_of(asks, rows, promised)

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


# route_speed


def test_a_routes_speed_is_all_its_runs_feet_over_all_their_seconds_past_the_terminal():
    day = pl.LazyFrame(
        [
            ping(0, 0),  # At the terminal.
            ping(20, 1000),
            ping(21, 1600),
            ping(20, 1000, vid="2"),
            ping(23, 1000, vid="2"),
            ping(20, 1000, vid="3", rt="9"),
            ping(21, 4000, vid="3", rt="9"),
            ping(20, 9000, vid="4", stsd=DAY - timedelta(days=1)),
        ]
    )
    _, known_at = span(DAY)
    rows = route_speed_day(day, DAY).sort("rt").collect().rows()
    assert rows == [(DAY, "22", 2.5, known_at), (DAY, "9", 50.0, known_at)]


def test_a_run_that_goes_backward_covers_no_feet_and_a_route_with_no_time_past_the_terminal_gives_no_row():
    day = [ping(20, 2000), ping(21, 1000), ping(20, 1000, vid="2"), ping(21, 1600, vid="2"), ping(20, 1000, rt="9")]
    rows = route_speed_day(pl.LazyFrame(day), DAY).select("rt", "route_fps").collect().rows()
    assert rows == [("22", 5.0)]


# Batch features' tables

CLOCK_CHANGES = [date(2027, 3, 13), date(2027, 11, 6)]  # The clocks change the next morning.


@pytest.mark.parametrize("feature", STORED, ids=lambda feature: feature.__name__)
def test_a_stored_feature_gives_the_columns_of_its_contract(feature, database):
    rows = feature(database_url=database, start=at(0), end=at(1))

    assert rows.collect_schema() == contract_of(feature).columns


def test_a_row_is_its_keys_newest_day_known_in_that_days_newest_build():
    older = DAY - timedelta(days=1)
    # Two days, each built again: the older once while it is the newest, and once after.
    builds = [(older, 9.0, 0), (older, 10.0, 3), (DAY, 11.0, 5), (older, 8.0, 7), (DAY, 12.0, 9)]
    rows = pl.LazyFrame([{"stsd": stsd, "rt": "22", "x": x, "known_at": at(minutes)} for stsd, x, minutes in builds])

    assert newest_day(rows, ("rt",), timedelta(days=2)).collect()["x"].to_list() == [9.0, 10.0, 11.0, 12.0]


@pytest.mark.parametrize("stsd", [DAY, date(2027, 7, 15), *CLOCK_CHANGES], ids=str)
def test_a_build_counts_until_max_age_after_its_day_was_first_known(stsd):
    max_age, second = timedelta(days=2), timedelta(seconds=1)
    last = span(stsd)[1] + max_age
    rows = pl.LazyFrame({"stsd": [stsd] * 2, "rt": ["22"] * 2, "known_at": [last, last + second]})

    assert newest_day(rows, ("rt",), max_age).collect()["known_at"].to_list() == [last]


@pytest.mark.parametrize("stsd", [DAY, *CLOCK_CHANGES], ids=str)
def test_a_day_is_built_once_its_positions_are_in(stsd):
    start, known_at = span(stsd)
    assert start + labeller.WINDOW <= known_at


def test_reach_is_the_longest_from_a_days_start_to_when_it_is_known():
    spans = [span(stsd) for stsd in (DAY, *CLOCK_CHANGES)]
    assert max(end - start for start, end in spans) == REACH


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

    modules = set(sys.modules)
    together = with_features(database, asks, [recent_speed])
    alone = pl.concat(with_features(database, asks[n], [recent_speed]) for n in range(asks.height))

    assert together["recent_fps"].to_list() == [None, 10.0, 15.0, None]
    assert together.equals(alone)
    # A server makes a graph a request, so none may be left behind.
    assert not [name for name in sys.modules.keys() - modules if name.startswith("temporary_module")]


def build(conn, stsd, fps, *, built_at=None):
    rows = pl.DataFrame({"stsd": [stsd], "rt": ["22"], "route_fps": [fps], "known_at": [known(stsd)]})
    add_day(conn, "route_speed", stsd, rows, built_at=built_at or known(stsd))


def known(stsd):
    return span(stsd)[1]


def route_fps(database, *moments):
    """The feature at each of `moments`, the same asked together, as for training, or one at a time, as when live."""
    asks = pl.DataFrame({"rt": "22", "made_at": moments})
    together = with_features(database, asks, [route_speed])
    assert together.equals(pl.concat(with_features(database, asks[n], [route_speed]) for n in range(asks.height)))
    return together["route_fps"].to_list()


def test_rebuilding_a_day_changes_only_the_asks_after_it(database, conn):
    hour = timedelta(hours=1)
    build(conn, DAY, 9.0, built_at=known(DAY) + hour)  # Late, but the day's first build.
    build(conn, DAY, 10.0, built_at=known(DAY) + 3 * hour)

    asks = [known(DAY) - hour, known(DAY), known(DAY) + 2 * hour, known(DAY) + 3 * hour]
    assert route_fps(database, *asks) == [None, 9.0, 9.0, 10.0]


def test_rebuilding_an_older_day_changes_no_ask_made_after_a_newer_day_was_known(database, conn):
    hour, newer = timedelta(hours=1), DAY + timedelta(days=1)
    build(conn, DAY, 9.0)
    build(conn, newer, 11.0)
    asks = [known(newer) + n * hour for n in (0, 2, 30, 47, 49, 60, 101)]
    before = route_fps(database, *asks)

    # The last two are after the newer day is too old to use, and the last when no pull for an ask reaches it.
    for hours in (1, 25, 46, 48, 100):
        build(conn, DAY, 1.0, built_at=known(newer) + hours * hour)

    assert before == [11.0, 11.0, 11.0, 11.0, None, None, None]
    assert route_fps(database, *asks) == before


def test_two_builds_of_a_day_at_once_are_a_first_and_a_later_one(database, conn):
    later = known(DAY) + timedelta(hours=1)
    with ThreadPoolExecutor() as pool, psycopg.connect(database, autocommit=True) as other:
        with conn.transaction():
            build(conn, DAY, 9.0)
            second = pool.submit(build, other, DAY, 10.0, built_at=later)
            with pytest.raises(TimeoutError):  # It waits for the first to commit.
                second.result(timeout=0.5)
        second.result(timeout=30)

    stored = conn.execute("SELECT route_fps, known_at FROM route_speed ORDER BY known_at").fetchall()
    assert stored == [(9.0, known(DAY)), (10.0, later)]


def test_only_the_features_asked_for_are_worked_out_and_joined_in_the_order_given():
    started = {}

    def constant(key, value, **limits):
        columns = {key: pl.String, value: pl.Int64, "known_at": pl.Datetime("us")}

        def feature(start: datetime) -> pl.LazyFrame:
            started[value] = start
            return pl.LazyFrame({key: ["a"], value: [1], "known_at": [at(0)]})

        feature.__name__ = value
        return contract(key=(key,), columns=columns, **limits)(feature)

    x = constant("line", "x", max_age=timedelta(days=2))
    y = constant("station", "y", max_age=timedelta(minutes=10), reach=timedelta(minutes=5))
    unasked = constant("vid", "z", max_age=timedelta(minutes=10))
    module = ad_hoc_utils.create_temporary_module(x, y, unasked)
    # No `vid`: an ask has only the keys of the features asked for.
    asks = pl.DataFrame({"line": ["a"], "station": ["a"], "made_at": [at(1)]})

    joined = with_features("postgresql://unused", asks, [module.y, module.x])

    # Each feature's inputs reach back as far as it needs, and no further.
    assert started == {"y": at(1 - 15), "x": at(1) - timedelta(days=2)}
    assert joined.columns == ["line", "station", "made_at", "y", "x"]
    assert joined.select("y", "x").rows() == [(1, 1)]


def test_no_asks_and_a_function_that_is_not_a_feature_are_errors():
    with pytest.raises(ValueError, match="no asks"):
        with_features("postgresql://unused", pl.DataFrame(schema={"made_at": pl.Datetime("us")}), [recent_speed])
    with pytest.raises(ValueError, match="pings is not a feature"):
        with_features("postgresql://unused", pl.DataFrame({"made_at": [at(0)]}), [pings])
