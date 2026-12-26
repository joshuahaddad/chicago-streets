"""Tests for chicago_streets.join and chicago_streets.asks: features joined to asks, and what a run for them reads.

The pipeline here is `DATA + FEATURE + JOIN + MODEL`: test_features' made-up pings, a made-up `route_speed`, and a toy
model.
"""

from datetime import datetime, timedelta

import polars as pl
import pytest
from polars.testing import assert_frame_equal
from test_features import PINGS, at

from chicago_streets.asks import run_asks
from chicago_streets.contracts import TIME, Contract, ContractError, Need, contract, contract_of, declaration_of
from chicago_streets.datasets.pings import pings
from chicago_streets.features.batch.route_speed import route_speed
from chicago_streets.features.streaming.recent_speed import recent_speed
from chicago_streets.join import join_features
from chicago_streets.pipeline import block

PULLS = []


@pytest.fixture(autouse=True)
def no_pulls():
    PULLS.clear()


@contract(key=("vid", "tmstmp"), columns=contract_of(pings).columns)
def made_up_pings(start: datetime, end: datetime) -> pl.LazyFrame:
    PULLS.append(("pings", start, end))
    return PINGS.filter(pl.col("known_at").is_between(start, end))


STORED_SPEED = contract_of(route_speed)
REACH = declaration_of(route_speed).reach


@contract(key=STORED_SPEED.key, columns=STORED_SPEED.columns, max_age=STORED_SPEED.max_age, reach=REACH)
def made_up_route_speed(start: datetime, end: datetime) -> pl.LazyFrame:
    PULLS.append(("route_speed", start, end))
    return pl.LazyFrame({"rt": ["22"] * 2, "route_fps": [11.0, 12.0], "known_at": [at(5), at(9)]})


@contract(
    key=("vid", "made_at"),
    columns={"vid": pl.String, "made_at": pl.Datetime("us"), "eta_s": pl.Float64},
    needs={"joined": Need(key=("vid", "made_at"), columns={"recent_fps": pl.Float64, "route_fps": pl.Float64})},
    trusted=True,
)
def eta(joined: pl.LazyFrame, feet: float = 1200.0) -> pl.LazyFrame:
    """A toy model: seconds to go `feet` at the bus's speed, or its route's. Eager, as a call to a real one is."""
    scored = joined.collect()
    assert scored.height > 0, "a model can't score an empty table"
    return scored.lazy().select("vid", "made_at", eta_s=feet / pl.coalesce("recent_fps", "route_fps"))


DATA = block(made_up_pings).rename({"made_up_pings": "pings"})
ROUTE_SPEED = block(made_up_route_speed).rename({"made_up_route_speed": "route_speed"})
FEATURE = block(recent_speed) + ROUTE_SPEED
MODEL = block(eta)
# A bus's route is a column of an ask, and doesn't tell two of them apart.
ASK = Contract(key=("vid", "made_at"), columns=pl.Schema({"vid": pl.String, "rt": pl.String, "made_at": TIME}))
ASKS = pl.DataFrame({"vid": ["1", "2", "9"], "rt": ["22", "9", "22"], "made_at": [at(5), at(8), at(12)]})


def joined(features, asks, *sources, ask=ASK):
    return run_asks(sum(sources, features + join_features(features, ask)), asks, ["joined"])["joined"]


def test_data_features_the_join_and_two_models_are_one_pipeline():
    one = DATA + FEATURE + join_features(FEATURE, ASK) + MODEL
    two = one + block(eta, feet=2400.0).rename({"eta": "eta_far"})
    ran = []

    tables = run_asks(two, ASKS, ["joined", "eta", "eta_far"], after=lambda function, name, rows: ran.append(name))

    assert sorted(name for name, *_ in PULLS) == ["pings", "route_speed"]
    assert sorted(ran) == ["eta", "eta_far", "joined", "pings", "recent_speed", "route_speed"]
    speeds = tables["joined"].select(pl.coalesce("recent_fps", "route_fps")).to_series()
    assert tables["eta"]["eta_s"].to_list() == (1200 / speeds).to_list()
    assert tables["eta_far"]["eta_s"].to_list() == (2400 / speeds).to_list()
    # Bus 9 has no pings, so its route's speed on the newest day known by 12 minutes is used.
    assert tables["joined"]["recent_fps"][2] is None and tables["eta"]["eta_s"][2] == 100.0
    assert run_asks(one, ASKS, ["eta"])["eta"].equals(tables["eta"])


@contract(
    key=("rt",),
    columns=lambda n: {"rt": pl.String, f"pinged_{n}": pl.UInt32, "known_at": pl.Datetime("us")},
    max_age=timedelta(minutes=30),
    reach=timedelta(minutes=45),
    needs={"pings": Need(columns={"rt": pl.String, "known_at": TIME})},
)
def route_pings(pings: pl.LazyFrame, n: int = 1) -> pl.LazyFrame:
    return pings.group_by("rt", "known_at").agg((pl.len() * n).alias(f"pinged_{n}"))


def test_features_on_one_source_share_a_pull_as_long_as_the_longest_needs_and_no_longer():
    shared = joined(FEATURE + block(route_pings), ASKS, DATA)

    assert sorted(PULLS) == [
        ("pings", at(5 - 75), at(12)),
        ("route_speed", at(5) - STORED_SPEED.max_age - REACH, at(12)),
    ]
    PULLS.clear()
    alone = [joined(feature, ASKS, DATA) for feature in (block(recent_speed), ROUTE_SPEED, block(route_pings))]
    assert [start for name, start, _ in PULLS if name == "pings"] == [at(5 - 30), at(5 - 75)]
    assert shared.columns == ["vid", "rt", "made_at", "recent_fps", "route_fps", "pinged_1"]
    assert shared["recent_fps"].null_count() < 3
    for one in alone:
        assert_frame_equal(shared.select(one.columns), one)


def test_a_feature_the_outputs_do_not_need_pulls_nothing_and_widens_nothing():
    features = FEATURE + block(route_pings)
    pipeline = (
        DATA
        + features
        + join_features(block(recent_speed), ASK)
        + join_features(features, ASK).rename({"joined": "all"})
    )

    run_asks(pipeline, ASKS, ["joined"])

    assert [("pings", at(5 - 30), at(12))] == PULLS


@contract(key=("vid", "tmstmp"), columns=contract_of(pings).columns)
def newest_pings() -> pl.LazyFrame:
    """A live source: it has no span to read."""
    return PINGS


def test_a_pipeline_need_not_read_every_name_that_run_asks_gives():
    speed = block(recent_speed)
    live = block(newest_pings).rename({"newest_pings": "pings"})

    assert run_asks(live + speed, ASKS, ["recent_speed"])["recent_speed"].height > 0
    assert_frame_equal(joined(speed, ASKS, live), joined(speed, ASKS, DATA))


PINGS_PULL = ("pings", at(5 - 30), at(12))
ROUTE_SPEED_PULL = ("route_speed", at(5) - STORED_SPEED.max_age - REACH, at(12))


@pytest.mark.parametrize(
    ("name", "pulls"),
    [
        ("pings", [ROUTE_SPEED_PULL]),
        ("recent_speed", [ROUTE_SPEED_PULL]),
        ("route_speed", [PINGS_PULL]),
        ("joined", []),
        ("eta", []),
    ],
)
def test_a_saved_table_replaces_a_step_and_what_only_it_needs_is_not_pulled(name, pulls):
    pipeline = DATA + FEATURE + join_features(FEATURE, ASK) + MODEL
    saved = run_asks(pipeline, ASKS, [name, "eta"])
    assert sorted(PULLS) == [PINGS_PULL, ROUTE_SPEED_PULL]
    PULLS.clear()

    again = run_asks(pipeline, ASKS, ["eta"], overrides={name: saved[name]})

    assert again["eta"].equals(saved["eta"])
    assert pulls == PULLS


def test_an_overridden_feature_does_not_lengthen_the_pull_of_a_source_it_shares():
    features = FEATURE + block(route_pings)
    pipeline = DATA + features + join_features(features, ASK)
    saved = run_asks(pipeline, ASKS, ["route_pings", "joined"])
    assert ("pings", at(5 - 75), at(12)) in PULLS
    PULLS.clear()

    again = run_asks(pipeline, ASKS, ["joined"], overrides={"route_pings": saved["route_pings"]})

    assert_frame_equal(again["joined"], saved["joined"])
    assert sorted(PULLS) == [PINGS_PULL, ROUTE_SPEED_PULL]


def test_a_saved_table_that_does_not_cover_the_asks_gives_nulls():
    speed = block(recent_speed)
    old = PINGS.filter(pl.col("known_at") < at(-60))
    tables = run_asks(DATA + speed + join_features(speed, ASK), ASKS, ["joined"], overrides={"pings": old})
    assert tables["joined"]["recent_fps"].to_list() == [None] * 3


def test_a_feature_with_settings_or_another_name_is_joined():
    features = block(route_pings) + block(route_pings, n=2).rename({"route_pings": "twice"})
    table = joined(features, ASKS, DATA)
    assert table.columns == ["vid", "rt", "made_at", "pinged_1", "pinged_2"]
    assert table["pinged_2"].equals(table["pinged_1"] * 2, check_names=False)


def test_a_feature_with_a_new_key_changes_no_key_that_a_model_needs():
    @contract(
        key=ASK.key,
        columns={"vid": pl.String, "made_at": TIME, "fps": pl.Float64},
        needs={"joined": Need(key=ASK.key, columns={"recent_fps": pl.Float64})},
    )
    def model(joined: pl.LazyFrame) -> pl.LazyFrame:
        return joined.select("vid", "made_at", fps="recent_fps")

    speed = block(recent_speed)
    before, after = (DATA + f + join_features(f, ASK) + block(model) for f in (speed, speed + ROUTE_SPEED))

    assert run_asks(before, ASKS, ["model"])["model"].equals(run_asks(after, ASKS, ["model"])["model"])


def test_two_buses_on_a_route_are_two_asks_when_only_the_route_has_a_feature():
    asks = pl.DataFrame({"vid": ["1", "3"], "rt": "22", "made_at": at(12)})
    assert joined(ROUTE_SPEED, asks)["route_fps"].to_list() == [12.0, 12.0]


def test_pipelines_that_share_their_data_features_and_join_add_up():
    def pipeline(model):
        features = block(recent_speed) + ROUTE_SPEED
        return DATA + features + join_features(features, ASK) + model

    both = pipeline(MODEL) + pipeline(block(eta, feet=2400.0).rename({"eta": "eta_far"}))

    tables = run_asks(both, ASKS, ["eta", "eta_far"])
    assert tables["eta_far"]["eta_s"].equals(tables["eta"]["eta_s"] * 2)
    assert sorted(name for name, *_ in PULLS) == ["pings", "route_speed"]


def test_asks_are_told_apart_by_their_key_and_keep_their_order():
    ask = Contract(key=("stpid", *ASK.key), columns=pl.Schema({"stpid": pl.String, **ASK.columns}))
    asks = pl.DataFrame({"n": [1, 2], "stpid": ["b", "a"], "vid": "1", "rt": "22", "made_at": at(5)})

    table = joined(FEATURE, asks, DATA, ask=ask)

    assert table["stpid"].to_list() == ["b", "a"] and "n" not in table.columns
    with pytest.raises(ContractError, match="joined breaks its contract: 1 rows repeat another's"):
        joined(FEATURE, asks, DATA)


@contract(
    key=("vid",),
    columns=contract_of(recent_speed).columns,
    max_age=lambda minutes: timedelta(minutes=minutes),
    needs=declaration_of(recent_speed).needs,
)
def aged(pings: pl.LazyFrame, minutes: int) -> pl.LazyFrame:
    return recent_speed(pings)


@contract(
    key=("vid",),
    columns={"vid": pl.String, "times": pl.UInt32, "known_at": TIME},
    max_age=timedelta(minutes=30),
    needs={"pings": Need(columns={"vid": pl.String, "known_at": TIME})},
)
def counted(pings: pl.LazyFrame, times: int = 1) -> pl.LazyFrame:
    """A feature whose setting isn't in its contract."""
    return pings.group_by("vid", "known_at").agg(times=pl.len() * times)


@contract(key=("vid", "tmstmp"), columns=contract_of(pings).columns, needs={"pings": Need(contract=contract_of(pings))})
def moving(pings: pl.LazyFrame) -> pl.LazyFrame:
    """Not a feature: it has no max_age."""
    return pings


def test_a_step_that_a_feature_reads_can_be_in_the_block_of_features():
    features = block(moving) + block(counted).rename({"pings": "moving"})
    assert joined(features, ASKS, DATA)["times"].null_count() < 3


def test_a_join_goes_with_its_features_however_they_are_written():
    join = join_features(block(counted), ASK)
    renamed = (block(counted) + join).rename({"counted": "renamed", "pings": "positions"})

    default = run_asks(DATA + block(counted, times=1) + join, ASKS, ["joined"])["joined"]
    wired = run_asks(DATA.rename({"pings": "positions"}) + renamed, ASKS, ["joined"])["joined"]

    assert default["times"].null_count() < 3
    assert_frame_equal(default, wired)


def test_a_saved_join_can_have_the_asks_in_another_order_and_with_null_keys():
    asks = ASKS.with_columns(vid=pl.Series(["1", None, "9"]))
    pipeline = DATA + FEATURE + JOIN
    saved = joined(FEATURE, asks, DATA).reverse()
    PULLS.clear()

    for table in (saved, saved.lazy()):
        assert run_asks(pipeline, asks, ["joined"], overrides={"joined": table})["joined"].equals(saved)
    assert PULLS == []


def asks_with(columns):
    return Contract(key=("vid",), columns=pl.Schema(columns))


JOIN = join_features(FEATURE, ASK)
NO_TIMES = pl.DataFrame(schema={"made_at": pl.Datetime("us")})
SAVED = ASKS.with_columns(recent_fps=1.0, route_fps=2.0)


def with_saved(table, name="joined", **settings):
    pipeline = (DATA + FEATURE + JOIN + MODEL).rename({"joined": name})
    return run_asks(pipeline, ASKS, ["eta"], overrides={name: table}, **settings)


NOT_THE_ASKS = "its rows aren't the asks', by ('vid', 'made_at')"
MISTAKES = {
    # Not a hint at a name the pipeline doesn't show, such as a source's own `start`.
    "a source left out": (
        lambda: run_asks(FEATURE + JOIN, ASKS, ["joined"]),
        "recent_speed needs 'pings', which no step makes and isn't given; "
        "there are ['asks', 'end', 'joined', 'route_speed', 'start']",
    ),
    "the join left out": (
        lambda: run_asks(DATA + FEATURE + MODEL, ASKS, ["eta"]),
        "eta needs 'joined', which no step makes and isn't given; "
        "there are ['asks', 'end', 'pings', 'recent_speed', 'route_speed', 'start']",
    ),
    "an output that no step makes": (
        lambda: run_asks(DATA + FEATURE + JOIN + MODEL, ASKS, ["etaa"]),
        "no step makes 'etaa'; did you mean 'eta'?",
    ),
    "an override that no step makes": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS, ["joined"], overrides={"ping": PINGS}),
        "no step makes 'ping'; did you mean 'pings'?",
    ),
    "an override of a table that run_asks gives": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS, ["joined"], overrides={"asks": ASKS}),
        "no step makes 'asks'; there are ['joined', 'pings', 'recent_speed', 'route_speed']",
    ),
    "an override that the outputs don't need": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS, ["recent_speed"], overrides={"route_speed": NO_TIMES}),
        "'route_speed' is overridden, and the outputs ['recent_speed'] don't need it",
    ),
    "an override that only another override needs": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS, ["joined"], overrides={"pings": PINGS, "recent_speed": NO_TIMES}),
        "'pings' is overridden, and the outputs ['joined'] don't need it",
    ),
    "an override that breaks its step's contract": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS, ["joined"], overrides={"joined": ASKS}),
        "can't override 'joined': joined breaks its contract: "
        "no column 'recent_fps'; there are ['made_at', 'rt', 'vid']",
    ),
    "a saved join without one of the asks": (
        lambda: with_saved(SAVED[[0, 2]]),
        f"can't override 'joined': {NOT_THE_ASKS}: 1 of 3 asks have no row, and 0 of 2 rows have no ask",
    ),
    "a saved join with a row for no ask": (
        lambda: with_saved(pl.concat([SAVED, SAVED[:1].with_columns(vid=pl.lit("7"))])),
        f"can't override 'joined': {NOT_THE_ASKS}: 0 of 3 asks have no row, and 1 of 4 rows have no ask",
    ),
    "a saved join from another time": (
        lambda: with_saved(SAVED.with_columns(pl.col("made_at") + timedelta(minutes=1))),
        f"can't override 'joined': {NOT_THE_ASKS}: 3 of 3 asks have no row, and 3 of 3 rows have no ask",
    ),
    "a saved join under another name": (
        lambda: with_saved(SAVED[[0, 2]], name="table"),
        f"can't override 'table': {NOT_THE_ASKS}: 1 of 3 asks have no row, and 0 of 2 rows have no ask",
    ),
    "a saved join with an ask's row twice and check_rows off": (
        lambda: with_saved(SAVED[[0, 0, 1, 2]], check_rows=False),
        f"can't override 'joined': {NOT_THE_ASKS}: 0 of 3 asks have no row, and 0 of 4 rows have no ask",
    ),
    "a saved join with one ask's row in place of another's and check_rows off": (
        lambda: with_saved(SAVED[[0, 0, 2]], check_rows=False),
        f"can't override 'joined': {NOT_THE_ASKS}: 1 of 3 asks have no row, and 0 of 3 rows have no ask",
    ),
    "a saved join for asks that repeat": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS[[0, 0, 2]], ["joined"], overrides={"joined": SAVED}),
        f"can't override 'joined': {NOT_THE_ASKS}: 0 of 3 asks have no row, and 1 of 3 rows have no ask",
    ),
    "asks without a feature's key": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS.rename({"vid": "vids"}), ["joined"]),
        "joined can't read asks: no column 'vid'; did you mean 'vids'?",
    ),
    "asks with a key of another type": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS.cast({"vid": pl.Int64}), ["joined"]),
        "joined can't read asks: 'vid' is Int64, not String",
    ),
    "asks without a time": (
        lambda: run_asks(DATA + FEATURE + JOIN, ASKS.drop("made_at"), ["joined"]),
        "can't read asks: no column 'made_at'; there are ['rt', 'vid']",
    ),
    "two features with one column": (
        lambda: join_features(FEATURE + ROUTE_SPEED.rename({"route_speed": "again"}), ASK),
        "again can't be joined: route_speed has a column 'route_fps' too",
    ),
    "a feature with a column of the asks": (
        lambda: join_features(FEATURE, asks_with({**ASK.columns, "recent_fps": pl.Float64})),
        "recent_speed can't be joined: asks has a column 'recent_fps' too",
    ),
    "a block with no feature": (
        lambda: join_features(DATA, ASK),
        "no feature to join, a step with a max_age, in ['pings']",
    ),
    "a feature that forgot its max_age": (
        lambda: join_features(FEATURE + block(moving), ASK),
        "moving can't be joined: it isn't a feature, as its contract has no max_age, and no step in the block reads it",
    ),
    "a feature whose key the asks don't have": (
        lambda: join_features(FEATURE, asks_with({"vid": pl.String, "made_at": TIME})),
        "route_speed can't be joined to the asks: no column 'rt'; there are ['made_at', 'vid']",
    ),
    "a contract of asks without a time": (
        lambda: join_features(FEATURE, asks_with({"vid": pl.String})),
        "features can't be joined to the asks: no column 'made_at'; there are ['vid']",
    ),
    "a join made from another variant of a feature": (
        lambda: run_asks(
            DATA + block(aged, minutes=30) + join_features(block(aged, minutes=10), ASK), ASKS, ["joined"]
        ),
        "joined was made for another aged: its max_age is 0:30:00, not 0:10:00",
    ),
    "a join made from a variant with the same contract": (
        lambda: run_asks(DATA + block(counted, times=3) + join_features(block(counted), ASK), ASKS, ["joined"]),
        "joined was made for another counted: its 'times' has another value",
    ),
    "a join made from another function with the same contract": (
        lambda: run_asks(
            DATA + block(aged, minutes=10).rename({"aged": "recent_speed"}) + join_features(block(recent_speed), ASK),
            ASKS,
            ["joined"],
        ),
        "joined was made for another recent_speed (aged): it is made by test_asks.aged, "
        "not chicago_streets.features.streaming.recent_speed.recent_speed",
    ),
    "two joins made from variants with the same contract": (
        lambda: run_asks(
            DATA + block(counted) + join_features(block(counted), ASK) + join_features(block(counted, times=3), ASK),
            ASKS,
            ["joined"],
        ),
        "two steps make 'joined', chicago_streets.join.joined and chicago_streets.join.joined; "
        "rename one with .rename({'joined': ...})",
    ),
    "steps in a circle": (
        lambda: run_asks(FEATURE.rename({"recent_speed": "pings"}), ASKS, ["pings"]),
        "steps need each other in a circle: pings -> pings",
    ),
}


@pytest.mark.parametrize(("run", "message"), MISTAKES.values(), ids=MISTAKES)
def test_a_mistake_in_a_pipeline_for_asks_is_found_without_reading_data(run, message):
    with pytest.raises(ContractError) as error:
        run()
    assert str(error.value) == message
    assert PULLS == []


def test_no_asks_is_an_error():
    with pytest.raises(ValueError, match="no asks"):
        run_asks(DATA + FEATURE, NO_TIMES, ["recent_speed"])
