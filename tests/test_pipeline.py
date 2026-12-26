"""Tests for chicago_streets.pipeline: blocks compose, compiling finds each mistake, and a run checks real tables.

The pipeline here is `SOURCE + SPEED + ETA`: made-up pings, each bus's speed over its last `n` pings, and a toy model.
"""

from datetime import datetime, timedelta

import polars as pl
import pytest
from hamilton.function_modifiers import check_output, config, parameterize, pipe_output, step, tag, value

from chicago_streets.contracts import Contract, ContractError, Feature, Need, contract, contract_of, pick
from chicago_streets.pipeline import block

T0 = datetime(2026, 11, 20, 14)
KNOWN_AT = {"known_at": pl.Datetime("us")}
PULLS = []


@contract(key=("vid", "known_at"), columns={"vid": pl.String, "rt": pl.String, "feet": pl.Int64, **KNOWN_AT})
def bus_pings(url: str) -> pl.LazyFrame:
    PULLS.append(url)
    feet = {"1": [0, 600, 1800], "2": [0, 300, 900]}
    return pl.LazyFrame(
        [
            {"vid": vid, "rt": "22", "feet": at, "known_at": T0 + timedelta(minutes=minute)}
            for vid, ats in feet.items()
            for minute, at in enumerate(ats)
        ]
    )


@contract(
    key=("vid",),
    columns=lambda n: {"vid": pl.String, f"speed_{n}": pl.Float64, **KNOWN_AT},
    needs={"bus_pings": Need(columns={"vid": pl.String, "feet": pl.Int64, **KNOWN_AT})},
)
def speed(bus_pings: pl.LazyFrame, n: int = 1) -> pl.LazyFrame:
    """Feet a second over the last `n` pings."""
    moved = pl.col("feet").diff(n).over("vid", order_by="known_at")
    return bus_pings.select("vid", (moved / (60 * n)).alias(f"speed_{n}"), "known_at")


@contract(
    key=("vid",),
    columns={"vid": pl.String, "eta_s": pl.Float64, **KNOWN_AT},
    needs=lambda column: {"speed": Need(key=("vid",), columns={column: pl.Float64, **KNOWN_AT})},
    trusted=True,
)
def eta(speed: pl.LazyFrame, column: str = "speed_1", feet: float = 1200.0) -> pl.LazyFrame:
    """A toy model: seconds to go `feet`, at each bus's newest speed. Eager, as a call to a real one is."""
    newest = speed.sort("known_at").collect().group_by("vid", maintain_order=True).last()
    assert newest.height > 0, "a model can't score an empty table"
    return newest.lazy().select("vid", eta_s=feet / pl.col(column), known_at="known_at")


SOURCE, SPEED, ETA = block(bus_pings), block(speed), block(eta)
GIVEN = {"url": "postgresql://unused"}


@pytest.fixture(autouse=True)
def no_pulls():
    PULLS.clear()


def etas(table):
    return dict(table.sort("vid").select("vid", "eta_s").iter_rows())


# Composing


def test_two_copies_of_a_feature_with_different_arguments_each_feed_their_own_model():
    slow = block(speed, n=2).rename({"speed": "slow"}) + block(eta, column="speed_2").rename(
        {"speed": "slow", "eta": "eta_slow"}
    )
    plan = (ETA + slow + SPEED + SOURCE).compile(GIVEN)

    tables = plan.run(["eta", "eta_slow", "slow"], GIVEN)

    assert tables["slow"].columns == ["vid", "speed_2", "known_at"]
    assert etas(tables["eta"]) == {"1": 60.0, "2": 120.0}
    assert etas(tables["eta_slow"]) == {"1": 80.0, "2": 160.0}


def test_renaming_a_whole_pipeline_keeps_its_inside_connected():
    copy = (SPEED + ETA).rename({"speed": "speed_b", "eta": "eta_b"})
    assert etas((SOURCE + copy).compile(GIVEN).run(["eta_b"], GIVEN)["eta_b"]) == {"1": 60.0, "2": 120.0}


def test_blocks_that_share_steps_add_up_to_one_of_each():
    slow = SPEED.rename({"speed": "slow"})
    first, second = SOURCE + SPEED + ETA, SOURCE + SPEED + slow + ETA.rename({"speed": "slow", "eta": "eta_slow"})

    assert SOURCE + SOURCE == SOURCE and block(speed, speed) == SPEED
    assert first + second == SOURCE + SPEED + ETA + slow + ETA.rename({"speed": "slow", "eta": "eta_slow"})
    tables = (first + second).compile(GIVEN).run(["eta", "eta_slow"], GIVEN)
    assert tables["eta"].equals(tables["eta_slow"]) and len(PULLS) == 1


def test_a_block_shows_what_each_step_reads_and_what_it_needs_from_outside():
    copy = (SPEED + ETA).rename({"speed": "speed_b", "eta": "eta_b"})
    assert repr(copy).splitlines() == [
        "speed_b (speed)  reads bus_pings",
        "eta_b (eta)      reads speed_b",
        "needs from outside: bus_pings",
    ]
    assert repr(block(bus_pings, url="secret")).splitlines() == [
        "bus_pings  reads nothing",
        "needs from outside: nothing",
    ]
    assert repr(block()) == "an empty block"


def test_a_default_and_the_same_value_given_are_one_step():
    assert block(eta) + block(eta, feet=1200.0) == ETA
    assert block(eta, feet=1200.0) + block(eta) == ETA


@pytest.mark.parametrize("other", [{"feet": 1.0}, {"feet": 1200}], ids=str)
def test_steps_with_other_settings_are_not_merged(other):
    with pytest.raises(ContractError, match="two steps make 'eta'"):
        (block(eta) + block(eta, **other)).compile()


def test_a_table_as_a_setting_is_alike_only_when_it_is_the_same_one():
    @contract(key=("vid",), columns={"vid": pl.String})
    def held(table: pl.DataFrame) -> pl.LazyFrame:
        return table.lazy()

    table = pl.DataFrame({"vid": ["1"]})
    assert len((block(held, table=table) + block(held, table=table)).steps) == 1
    assert len((block(held, table=table) + block(held, table=table.clone())).steps) == 2


def test_only_keeps_what_its_outputs_need_whatever_else_is_in_the_block():
    @contract(key=("vid",), columns={"vid": pl.String})
    def weather(api_key: str) -> pl.LazyFrame:
        raise AssertionError("a step no output needs was run")

    everything = SOURCE + SPEED + ETA + block(weather)

    assert everything.only("speed") == SOURCE + SPEED
    assert everything.only("speed").compile(GIVEN).run(["speed"], GIVEN)["speed"].height == 6
    with pytest.raises(ContractError, match="weather needs 'api_key'"):
        everything.compile(GIVEN)
    with pytest.raises(ContractError, match="no step makes 'sped'; did you mean 'speed'?"):
        everything.only("sped")


def test_an_argument_with_a_default_is_not_wired_to_a_step_of_its_name():
    n = block(bus_pings).rename({"bus_pings": "n"})
    assert (SOURCE + SPEED + n).compile(GIVEN).run(["speed"], GIVEN)["speed"].columns[1] == "speed_1"


def test_picking_a_column_that_the_schema_does_not_have_is_an_error_that_names_it():
    schema = pl.Schema({"vid": pl.String, "pdist": pl.Int32, **KNOWN_AT})
    assert pick(schema, "vid", "pdist") == {"vid": pl.String, "pdist": pl.Int32}
    with pytest.raises(ContractError, match="no column 'pdits'; did you mean 'pdist'"):
        pick(schema, "vid", "pdits")


def test_a_contract_follows_the_arguments_that_it_names():
    @contract(
        key=lambda levels: levels,
        columns=lambda levels: {**dict.fromkeys(levels, pl.String), "buses": pl.UInt32},
        needs=lambda levels: {"bus_pings": Need(columns={**dict.fromkeys(levels, pl.String), "vid": pl.String})},
    )
    def count(bus_pings: pl.LazyFrame, levels: tuple[str, ...]) -> pl.LazyFrame:
        return bus_pings.group_by(levels).agg(buses=pl.col("vid").n_unique())

    plan = (SOURCE + block(count, levels=("rt",))).compile(GIVEN)

    assert contract_of(count, {"levels": ("rt", "vid")}).key == ("rt", "vid")
    assert plan.steps["count"].contract.key == ("rt",)
    assert plan.run(["count"], GIVEN)["count"].rows() == [("22", 2)]
    with pytest.raises(ContractError, match="count: its contract depends on 'levels', which isn't set"):
        block(count)


# What compiling finds


@contract(
    key=("vid",),
    columns={"vid": pl.String, "x": pl.Float64},
    needs=lambda column: {"speed": Need(columns={"vid": pl.String, column: pl.Float64})},
)
def reads(speed: pl.LazyFrame, column: str = "speed_1", output: str = "x") -> pl.LazyFrame:
    return speed.select("vid", (pl.col(column) * 2).alias(output))


@contract(key=("vid",), columns={"vid": pl.String}, needs={"speed": Need(columns={"vid": pl.String})})
def reads_text_as_a_number(speed: pl.LazyFrame) -> pl.LazyFrame:
    return speed.filter(pl.col("vid") > 2).select("vid")


@contract(key=("vid",), columns={"vid": pl.String}, needs={"speed": Need(columns={"vid": pl.String})})
def reads_more_than_it_says(speed: pl.LazyFrame, column: str) -> pl.LazyFrame:
    return speed.filter(pl.col(column) > 0).select("vid")


@contract(key=("vid",), columns={"vid": pl.String}, needs={"speed": Need(columns={"vid": pl.String})}, trusted=True)
def trusted_reads_more_than_it_says(speed: pl.LazyFrame) -> pl.LazyFrame:
    return speed.filter(pl.col("speed_1") > 0).select("vid").unique()


@contract(key=("vid",), columns={"vid": pl.String}, trusted=True)
def says_nothing(speed: pl.LazyFrame) -> pl.LazyFrame:
    raise AssertionError("a trusted step was run")


SPEEDS = contract_of(speed).columns


def needing(**need):
    @contract(key=("vid",), columns={"vid": pl.String}, needs={"speed": Need(**need)}, trusted=True)
    def needy(speed: pl.LazyFrame) -> pl.LazyFrame:
        raise AssertionError("a trusted step was run")

    return block(needy)


@contract(key=("vid",), columns={"vid": pl.String})
def takes_a_number(speed: int) -> pl.LazyFrame:
    return pl.LazyFrame({"vid": [speed]})


MISTAKES = {
    "an input no step makes": (
        lambda: SOURCE + SPEED + ETA.rename({"speed": "sped"}),
        "eta needs 'sped', which no step makes and isn't given; did you mean 'speed'?",
    ),
    "renaming a name the block doesn't have": (
        lambda: SOURCE + SPEED + ETA.rename({"sped": "speed"}),
        "can't rename 'sped': the block has no such input or output; did you mean 'speed'?",
    ),
    "a setting no step has": (
        lambda: SOURCE + block(speed, m=2),
        "can't set 'm': no step in the block has that argument; there are ['bus_pings', 'n']",
    ),
    "two steps making one output": (
        lambda: SOURCE + SPEED + ETA + block(eta, feet=1.0),
        "two steps make 'eta', test_pipeline.eta and test_pipeline.eta; rename one with .rename({'eta': ...})",
    ),
    "an output that is also given": (
        lambda: SOURCE + SPEED.rename({"speed": "url"}),
        "'url' is given, and url (speed) makes it too",
    ),
    "a source left out, which isn't guessed to be the step itself": (
        lambda: (
            SOURCE.rename({"bus_pings": "pings"})
            + SPEED.rename({"speed": "bus_ping"})
            + ETA.rename({"speed": "bus_ping"})
        ),
        "bus_ping (speed) needs 'bus_pings', which no step makes and isn't given; there are ['eta', 'pings', 'url']",
    ),
    "a missing column, from the body": (
        lambda: SOURCE + SPEED + block(reads_more_than_it_says, column="sped_1"),
        "reads_more_than_it_says can't read speed: no column 'sped_1'; did you mean 'speed_1'?",
    ),
    "a column that a step reads and doesn't say so": (
        lambda: SOURCE + SPEED + block(reads_more_than_it_says, column="speed_1"),
        "reads_more_than_it_says can't read speed: it reads 'speed_1', which its needs don't name",
    ),
    "a step that doesn't say what it reads, though it is trusted": (
        lambda: SOURCE + SPEED + block(says_nothing),
        "says_nothing doesn't say what it reads of speed: add needs={'speed': Need(columns=...)} to its contract",
    ),
    "a need that names no column": (
        lambda: SOURCE + SPEED + needing(),
        "needy doesn't say what it reads of speed: add needs={'speed': Need(columns=...)} to its contract",
    ),
    "a missing column, declared": (
        lambda: SOURCE + SPEED + block(eta, column="speed_2").rename({"eta": "eta_2"}),
        "eta_2 (eta) can't read speed: no column 'speed_2'; did you mean 'speed_1'?",
    ),
    "a column of the wrong type, from the body": (
        lambda: SOURCE + SPEED + block(reads_text_as_a_number),
        "reads_text_as_a_number can't read speed: ComputeError: cannot compare string with numeric type (i32)",
    ),
    "a column of the wrong type, declared": (
        lambda: SOURCE + SPEED + needing(columns={"speed_1": pl.Int64}),
        "needy can't read speed: 'speed_1' is Float64, not Int64",
    ),
    "a wrong key": (
        lambda: SOURCE + SPEED + needing(key=("rt",)),
        "needy needs one ('rt',) a row from speed, which has one ('vid',) a row",
    ),
    "a need of no input": (
        lambda: SOURCE + SPEED + block(eta, speed=1),
        "eta has a need of 'speed', which isn't a table that is made or given",
    ),
    "a body that breaks its contract": (
        lambda: SOURCE + SPEED + block(reads, output="y"),
        "reads breaks its contract: no column 'x'; there are ['vid', 'y']",
    ),
    "a contract other than the one a step was made for": (
        lambda: SOURCE + SPEED + needing(contract=Feature(key=("vid",), columns=SPEEDS, max_age=timedelta(1))),
        "needy was made for another speed: its max_age is None, not 1 day, 0:00:00",
    ),
    "a contract with a column that the step doesn't make": (
        lambda: SOURCE + SPEED + needing(contract=Contract(key=("vid",), columns=pl.Schema({**SPEEDS, "x": pl.Int8}))),
        "needy was made for another speed: no column 'x'; there are ['known_at', 'speed_1', 'vid']",
    ),
    "steps in a circle": (
        lambda: SOURCE + SPEED.rename({"speed": "fast", "bus_pings": "fast"}),
        "steps need each other in a circle: fast -> fast",
    ),
    "a function with no contract": (
        lambda: SOURCE + block(etas),
        "etas has no contract, so it can't be a step",
    ),
}


@pytest.mark.parametrize(("pipeline", "message"), MISTAKES.values(), ids=MISTAKES)
def test_a_mistake_is_found_without_reading_data(pipeline, message):
    with pytest.raises(ContractError) as error:
        pipeline().compile(GIVEN)
    assert str(error.value) == message
    assert PULLS == []


@pytest.mark.parametrize("need", [{"key": ("vid",)}, {"contract": contract_of(speed)}], ids=str)
def test_a_key_needed_of_a_table_that_is_given_is_an_error_and_not_ignored(need):
    with pytest.raises(ContractError, match="needy needs a key of speed, which is given"):
        needing(**need).compile({"speed": pl.DataFrame(schema=SPEEDS)})


@pytest.mark.parametrize("kind", [pl.DataFrame, pl.LazyFrame])
def test_a_table_that_is_given_needs_its_columns_declared_too(kind):
    with pytest.raises(ContractError, match="says_nothing doesn't say what it reads of speed"):
        block(says_nothing).compile({"speed": kind(schema=SPEEDS)})
    with pytest.raises(ContractError, match="needy can't read speed: no column 'x'"):
        needing(columns={"x": pl.Int8}).compile({"speed": kind(schema=SPEEDS)})


def test_a_trusted_step_is_given_only_the_columns_it_says_it_reads():
    plan = (SOURCE + SPEED + block(trusted_reads_more_than_it_says)).compile(GIVEN)
    for overrides in ({}, {"speed": GOOD}):
        with pytest.raises(pl.exceptions.ColumnNotFoundError, match="speed_1"):
            plan.run(["trusted_reads_more_than_it_says"], GIVEN, overrides=overrides)


def test_an_input_of_another_python_type_is_found_too():
    with pytest.raises(ContractError, match="takes_a_number is expecting speed:<class 'int'>"):
        (SOURCE + SPEED + block(takes_a_number)).compile(GIVEN)


def first_row(rows: pl.LazyFrame) -> pl.LazyFrame:
    return rows.head(1)


@pytest.mark.parametrize(
    "decorator",
    [
        check_output(importance="fail"),
        pipe_output(step(first_row)),
        parameterize(copy={"n": value(2)}),
        config.when(city="chicago"),
        tag(team="buses"),
    ],
    ids=lambda decorator: type(decorator).__name__,
)
@pytest.mark.parametrize("contract_first", [True, False])
def test_a_function_with_a_hamilton_decorator_is_not_a_step(decorator, contract_first):
    def decorated(n: int = 1) -> pl.LazyFrame:
        return pl.LazyFrame({"vid": ["1"]})

    promise = contract(key=("vid",), columns={"vid": pl.String})
    function = decorator(promise(decorated)) if contract_first else promise(decorator(decorated))
    with pytest.raises(ContractError, match="decorated has a Hamilton decorator, which a pipeline would ignore"):
        block(function)


# Running


def test_a_run_makes_only_what_its_outputs_need_and_a_shared_step_once():
    seen = []
    pipeline = SOURCE + SPEED + ETA + block(eta, feet=2400.0).rename({"eta": "eta_far"})
    plan = pipeline.compile(GIVEN, after=lambda function, name, rows: seen.append((function, name, rows.height)))

    plan.run(["eta", "eta_far"], GIVEN)
    assert seen == [(bus_pings, "bus_pings", 6), (speed, "speed", 6), (eta, "eta", 2), (eta, "eta_far", 2)]
    assert len(PULLS) == 1

    seen.clear()
    plan.run(["speed"], GIVEN)
    assert [name for _, name, _ in seen] == ["bus_pings", "speed"]
    with pytest.raises(ContractError, match="no step makes 'sped'; did you mean 'speed'?"):
        plan.run(["sped"], GIVEN)


@contract(key=("vid",), columns={"vid": pl.String, "speed_1": pl.Float64, **KNOWN_AT})
def stored(rows: pl.DataFrame) -> pl.LazyFrame:
    return rows.lazy()


GOOD = pl.DataFrame({"vid": ["1", "1"], "speed_1": [1.0, 2.0], "known_at": [T0, T0 + timedelta(minutes=1)]})


def test_real_tables_are_checked_against_the_contract():
    def run(rows, check_rows=True):
        return block(stored, rows=rows).compile(check_rows=check_rows).run(["stored"])["stored"]

    assert run(GOOD).equals(GOOD)
    for rows, message in (
        (GOOD.drop("speed_1"), "stored breaks its contract: no column 'speed_1'; there are"),
        (GOOD.cast({"speed_1": pl.Int64}), "stored breaks its contract: 'speed_1' is Int64, not Float64"),
        (GOOD.with_columns(x=1), r"stored breaks its contract: it doesn't name the columns \['x'\]"),
        (GOOD.vstack(GOOD[:1]), r"stored breaks its contract: 1 rows repeat another's \['vid', 'known_at'\]"),
    ):
        with pytest.raises(ContractError, match=message):
            run(rows)
    # Only the check of the rows is off.
    assert run(GOOD.vstack(GOOD[:1]), check_rows=False).height == 3
    with pytest.raises(ContractError, match="no column 'speed_1'"):
        run(GOOD.drop("speed_1"), check_rows=False)


@pytest.mark.parametrize("table", [GOOD, GOOD.lazy()], ids=["DataFrame", "LazyFrame"])
def test_an_override_is_used_in_place_of_its_step_and_the_steps_only_it_needs(table):
    seen = []
    pipeline = SOURCE + SPEED + ETA
    plan = pipeline.compile(GIVEN, after=lambda function, name, rows: seen.append(name))

    tables = plan.run(["speed", "eta"], overrides={"speed": table})

    assert tables["speed"].equals(GOOD) and etas(tables["eta"]) == {"1": 600.0}
    assert seen == ["eta"] and PULLS == []


def test_an_overridden_table_is_checked_as_its_steps_own_is_before_any_step_runs():
    # `other` still reads the source, so a run that started would pull.
    pipeline = SOURCE + SPEED + SPEED.rename({"speed": "other"})
    plan, live = (pipeline.compile(GIVEN, check_rows=check) for check in (True, False))

    for table, message in (
        (GOOD.drop("speed_1"), "can't override 'speed': speed breaks its contract: no column 'speed_1'; there are"),
        (GOOD.cast({"speed_1": pl.Int64}), "'speed_1' is Int64, not Float64"),
        (GOOD.with_columns(x=1), r"it doesn't name the columns \['x'\]"),
        (GOOD.vstack(GOOD[:1]), r"1 rows repeat another's \['vid', 'known_at'\]"),
    ):
        with pytest.raises(ContractError, match=message):
            plan.run(["other", "speed"], GIVEN, overrides={"speed": table})
    assert PULLS == []
    repeated = GOOD.vstack(GOOD[:1])
    assert live.run(["speed"], overrides={"speed": repeated})["speed"].height == 3


SOURCE_ROWS = GOOD.select("vid", "known_at", rt=pl.lit("22"), feet=pl.lit(1, pl.Int64))
UNUSABLE = {
    "an override no step makes": (
        {"overrides": {"sped": GOOD}},
        "no step makes 'sped'; did you mean 'speed'?",
    ),
    "an override that the outputs don't need": (
        {"outputs": ["speed"], "overrides": {"eta": GOOD.rename({"speed_1": "eta_s"})}},
        "'eta' is overridden, and the outputs ['speed'] don't need it",
    ),
    "an override that only another override needs": (
        {"overrides": {"speed": GOOD, "bus_pings": SOURCE_ROWS}},
        "'bus_pings' is overridden, and the outputs ['eta'] don't need it",
    ),
    "a given table that a step makes": (
        {"given": {**GIVEN, "speed": GOOD}},
        "'speed' is given, and speed makes it; to replace it, pass it in overrides",
    ),
    "a given name that no step reads": (
        {"given": {**GIVEN, "urls": "postgresql://unused"}},
        "'urls' is given, and no step reads it; did you mean 'url'?",
    ),
}


@pytest.mark.parametrize(("arguments", "message"), UNUSABLE.values(), ids=UNUSABLE)
def test_a_table_or_value_that_would_be_ignored_is_refused_before_any_step_runs(arguments, message):
    plan = (SOURCE + SPEED + ETA).compile(GIVEN)
    with pytest.raises(ContractError) as error:
        plan.run(**{"outputs": ["eta"], "given": GIVEN, **arguments})
    assert str(error.value) == message
    assert PULLS == []


def test_a_setting_is_not_shown_or_logged_when_its_step_fails(caplog):
    @contract(key=("vid",), columns={"vid": pl.String})
    def failing(url: str) -> pl.LazyFrame:
        raise OSError("no connection")

    pipeline = block(failing, url="postgresql://name:secret@host/db")
    with pytest.raises(OSError, match="no connection"):
        pipeline.compile().run(["failing"])
    # Hamilton logs a failed step's inputs, so a URL is a setting.
    assert "failing" in caplog.text and "secret" not in caplog.text + repr(pipeline)
