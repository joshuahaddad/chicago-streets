"""Tests for the batch and streaming features and the join to them: each feature's rows, and that none knows
the future."""

import pkgutil
import re
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import polars as pl
import psycopg
import pytest
from conftest import polled, vehicle
from polars.testing import assert_frame_equal

from chicago_streets import datasets
from chicago_streets.asks import run_asks
from chicago_streets.contracts import (
    TIME,
    Contract,
    ContractError,
    Feature,
    Need,
    contract,
    contract_of,
    contracted,
    declaration_of,
    pick,
)
from chicago_streets.datasets.pings import SCHEMA, pings
from chicago_streets.features import batch, streaming
from chicago_streets.features.batch import table
from chicago_streets.features.batch.route_speed import route_speed, route_speed_day
from chicago_streets.features.batch.table import REACH, add_day, build_of, newest_day, simulate, span, stored
from chicago_streets.features.streaming.last_ping import last_ping
from chicago_streets.features.streaming.recent_speed import recent_speed
from chicago_streets.ingest.bus_tracker import writer
from chicago_streets.join import as_of, join_features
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
# On-demand features need asks, and have their own tests (`test_on_demand`).
FEATURES = [*contracted(batch), *contracted(streaming)]
STORED = [feature for feature in FEATURES if build_of(feature)]
WORKED_OUT = [step for step in FEATURES if step not in STORED]


def test_the_features_are_found_one_a_module():
    assert {recent_speed, route_speed_day, route_speed} <= set(FEATURES)
    found = [info for kind in (batch, streaming) for info in pkgutil.walk_packages(kind.__path__, f"{kind.__name__}.")]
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


# last_ping


def positions(*pings):
    return last_ping(pl.LazyFrame(pings, schema=SCHEMA)).sort("known_at").collect()["bus_pdist"].to_list()


def test_a_ping_that_lands_after_a_newer_one_does_not_move_the_bus_back():
    assert positions(ping(0, 600), ping(2, 1800), ping(1, 1000, lag_s=180)) == [600, 1800]


def test_a_ping_over_10_minutes_late_is_not_where_the_bus_is():
    assert positions(ping(0, 600, lag_s=600), ping(20, 900, lag_s=601)) == [600]


def test_of_two_pings_committed_together_the_later_made_is_kept():
    assert positions(ping(0, 600, lag_s=60), ping(1, 900, lag_s=0)) == [900]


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
def test_a_build_counts_until_max_age_after_its_day_was_due(stsd):
    max_age, second = timedelta(days=2), timedelta(seconds=1)
    last = span(stsd)[1] + max_age
    rows = pl.LazyFrame({"stsd": [stsd] * 2, "rt": ["22"] * 2, "known_at": [last, last + second]})

    assert newest_day(rows, ("rt",), max_age).collect()["known_at"].to_list() == [last]


@pytest.mark.parametrize("stsd", [DAY, *CLOCK_CHANGES], ids=str)
def test_a_day_is_built_once_its_positions_are_in(stsd):
    start, known_at = span(stsd)
    assert start + labeller.WINDOW <= known_at


def test_reach_is_the_longest_from_a_days_start_to_when_it_is_due():
    spans = [span(stsd) for stsd in (DAY, *CLOCK_CHANGES)]
    assert max(end - start for start, end in spans) == REACH


# Joined to asks


def joined(features, asks, *sources):
    """The features joined to asks told apart by all their columns."""
    ask = Contract(key=tuple(asks.columns), columns=asks.schema)
    return run_asks(sum(sources, features + join_features(features, ask)), asks, ["joined"])["joined"]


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

    source, feature = block(pings, database_url=database), block(recent_speed)

    modules = set(sys.modules)
    together = joined(feature, asks, source)
    alone = pl.concat(joined(feature, asks[n], source) for n in range(asks.height))

    assert together["recent_fps"].to_list() == [None, 10.0, 15.0, None]
    assert together.equals(alone)
    # A server makes a graph a request, so none may be left behind.
    assert not [name for name in sys.modules.keys() - modules if name.startswith("temporary_module")]


def build(conn, stsd, fps):
    rows = pl.DataFrame({"stsd": [stsd], "rt": ["22"], "route_fps": [fps], "known_at": [due(stsd)]})
    add_day(conn, "route_speed", stsd, rows)


def build_at(landed, conn, stsd, fps):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(table, "utc_now", lambda: landed)
        build(conn, stsd, fps)


def due(stsd):
    return span(stsd)[1]


def route_fps(database, *moments):
    """The feature at each of `moments`, the same asked together, as for training, or one at a time, as when live."""
    asks = pl.DataFrame({"rt": "22", "made_at": moments})
    feature = block(route_speed, database_url=database)
    together = joined(feature, asks)
    assert together.equals(pl.concat(joined(feature, asks[n]) for n in range(asks.height)))
    return together["route_fps"].to_list()


def test_rebuilding_a_day_changes_only_the_asks_after_it(database, conn):
    hour = timedelta(hours=1)
    build_at(due(DAY), conn, DAY, 9.0)
    build_at(due(DAY) + 3 * hour, conn, DAY, 10.0)

    asks = [due(DAY) - hour, due(DAY), due(DAY) + 2 * hour, due(DAY) + 3 * hour]
    assert route_fps(database, *asks) == [None, 9.0, 9.0, 10.0]


def test_a_first_build_that_lands_late_is_used_only_from_when_it_landed(database, conn):
    older, minute = DAY - timedelta(days=1), timedelta(minutes=1)
    landed = due(DAY) + 90 * minute  # 09:00 in Chicago.
    build_at(due(older), conn, older, 8.0)
    build_at(landed, conn, DAY, 9.0)

    assert route_fps(database, landed - 60 * minute, landed - minute, landed, landed + minute) == [8.0, 8.0, 9.0, 9.0]


def test_a_backfilled_day_is_not_used_before_it_landed_nor_taken_for_a_fresh_one(database, conn):
    hour, landed = timedelta(hours=1), due(DAY) + timedelta(days=10)
    build_at(landed, conn, DAY, 9.0)

    assert route_fps(database, due(DAY) + hour, landed, landed + hour) == [None, None, None]


def test_a_day_that_lands_after_the_next_one_is_never_used(database, conn):
    hour, newer = timedelta(hours=1), DAY + timedelta(days=1)
    build_at(due(newer), conn, newer, 11.0)
    build_at(due(newer) + 23 * hour, conn, DAY, 9.0)

    # The last two are after the newer day is too old to use, and before the older one would be.
    asks = [due(newer) - hour, *(due(newer) + n * hour for n in (0, 22, 23, 48, 49, 70))]
    assert route_fps(database, *asks) == [None, 11.0, 11.0, 11.0, 11.0, None, None]


def test_rebuilding_an_older_day_changes_no_ask_made_after_a_newer_day_was_known(database, conn):
    hour, newer = timedelta(hours=1), DAY + timedelta(days=1)
    build_at(due(DAY), conn, DAY, 9.0)
    build_at(due(newer), conn, newer, 11.0)
    asks = [due(newer) + n * hour for n in (0, 2, 30, 47, 49, 60, 101)]
    before = route_fps(database, *asks)

    # The last two are after the newer day is too old to use, and the last when no pull for an ask reaches it.
    for hours in (1, 25, 46, 48, 100):
        build_at(due(newer) + hours * hour, conn, DAY, 1.0)

    assert before == [11.0, 11.0, 11.0, 11.0, None, None, None]
    assert route_fps(database, *asks) == before


def test_two_builds_of_a_day_at_once_are_each_known_from_when_they_were_written(database, conn, monkeypatch):
    first, later = due(DAY), due(DAY) + timedelta(hours=1)
    monkeypatch.setattr(table, "utc_now", lambda: first)
    with ThreadPoolExecutor() as pool, psycopg.connect(database, autocommit=True) as other:
        with conn.transaction():
            build(conn, DAY, 9.0)
            second = pool.submit(build, other, DAY, 10.0)
            with pytest.raises(TimeoutError):  # It waits for the first to commit.
                second.result(timeout=0.5)
            monkeypatch.setattr(table, "utc_now", lambda: later)
        second.result(timeout=30)

    stored = conn.execute("SELECT route_fps, known_at FROM route_speed ORDER BY known_at").fetchall()
    assert stored == [(9.0, first), (10.0, later)]


# Simulated days


def test_old_questions_get_values_from_simulated_days_and_nothing_is_stored(database, conn):
    for minutes, pdist in ((0, 1000), (1, 1600), (2, 2200)):
        store(conn, minutes, pdist)
    build_at(due(DAY) + timedelta(days=10), conn, DAY, 9.0)
    counts = "SELECT (SELECT count(*) FROM positions), (SELECT count(*) FROM route_speed)"
    before = conn.execute(counts).fetchone()
    # A write through this URL is an error.
    read_only = f"{database}?options=-c%20default_transaction_read_only%3Don"

    simulated = simulate(route_speed, block(pings, database_url=read_only), [DAY, DAY])

    asks = pl.DataFrame({"rt": "22", "made_at": [due(DAY) - timedelta(seconds=1), due(DAY), due(DAY) + timedelta(1)]})
    feature = block(route_speed, database_url=database)
    pipeline = feature + join_features(feature, Contract(key=("rt", "made_at"), columns=asks.schema))
    stored_only = run_asks(pipeline, asks, ["joined"])["joined"]
    replayed = run_asks(pipeline, asks, ["joined"], overrides={"route_speed": simulated})["joined"]
    assert stored_only["route_fps"].to_list() == [None, None, None]
    assert replayed["route_fps"].to_list() == [None, 10.0, 10.0]
    assert conn.execute(counts).fetchone() == before


@contract(
    key=("stsd", "rt"),
    columns={"stsd": pl.Date, "rt": pl.String, "pings_seen": pl.UInt32, "known_at": TIME},
    needs={"pings": Need(columns=pick(SCHEMA, "rt", "known_at"))},
)
def pings_seen_day(pings, stsd):
    """It takes every ping it is given, and stamps its rows with the first one's time."""
    rows = pings.group_by("rt").agg(pings_seen=pl.len(), known_at=pl.col("known_at").min())
    return rows.select(pl.lit(stsd).alias("stsd"), "rt", "pings_seen", "known_at")


pings_seen = stored("pings_seen", pings_seen_day, max_age=timedelta(days=2))


@pytest.mark.parametrize("stsd", [DAY, *CLOCK_CHANGES], ids=str)
def test_a_simulated_day_is_known_at_0730_from_the_pings_known_by_then(stsd, monkeypatch):
    morning = datetime.combine(stsd + timedelta(days=1), time(7, 30), tzinfo=ZoneInfo("America/Chicago"))
    built = morning.astimezone(UTC).replace(tzinfo=None)
    monkeypatch.setattr(table, "utc_now", lambda: built)
    pulls = []

    @contract(key=("vid", "tmstmp"), columns=SCHEMA)
    def made_up(start, end):
        pulls.append((start, end))
        landed = [built - timedelta(hours=1), built, built + timedelta(seconds=1)]
        rows = [ping(n, 1000) | {"known_at": known_at} for n, known_at in enumerate(landed)]
        table = pl.LazyFrame(rows, schema=SCHEMA)
        return table.filter(pl.col("known_at").is_between(start, end))

    before = stsd - timedelta(days=1)
    simulated = simulate(pings_seen, block(made_up).rename({"made_up": "pings"}), [stsd, before])

    assert simulated.schema == contract_of(pings_seen).columns
    assert simulated.rows() == [("22", 2, built)]
    assert pulls == [span(before), span(stsd)]  # A day at a time.


@pytest.mark.parametrize("fixed", [["start"], ["end"], ["end", "start"]], ids=str)
def test_a_simulated_day_is_an_error_when_its_source_has_a_range_of_its_own(fixed):
    @contract(key=("vid", "tmstmp"), columns=SCHEMA)
    def made_up(start, end):
        raise AssertionError("it was read")

    source = block(made_up, **dict.fromkeys(fixed, at(0))).rename({"made_up": "pings"})
    with pytest.raises(ContractError, match=re.escape(f"pings (made_up) has {fixed} set")):
        simulate(pings_seen, source, [DAY])


def test_simulating_a_day_before_it_is_due_is_an_error(monkeypatch):
    @contract(key=("vid", "tmstmp"), columns=SCHEMA)
    def made_up(start, end):
        raise AssertionError("it was read")

    monkeypatch.setattr(table, "utc_now", lambda: due(DAY) - timedelta(seconds=1))
    with pytest.raises(ValueError, match=f"service day {DAY} can't be built before it is due"):
        simulate(pings_seen, block(made_up).rename({"made_up": "pings"}), [DAY])


def test_simulating_a_feature_that_is_not_stored_is_an_error():
    with pytest.raises(ContractError, match="recent_speed isn't a stored feature"):
        simulate(recent_speed, block(pings, database_url="postgresql://unused"), [DAY])
