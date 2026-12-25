"""Tests for chicago_streets.pipeline: blocks compose.

The pipeline here is `SOURCE + SPEED + ETA`: made-up pings, each bus's speed over its last `n` pings, and a toy model.
"""

from datetime import datetime, timedelta

import polars as pl
import pytest

from chicago_streets.contracts import ContractError, contract, contract_of
from chicago_streets.pipeline import block

T0 = datetime(2026, 11, 20, 14)
KNOWN_AT = {"known_at": pl.Datetime("us")}


@contract(key=("vid", "known_at"), columns={"vid": pl.String, "rt": pl.String, "feet": pl.Int64, **KNOWN_AT})
def bus_pings(url: str) -> pl.LazyFrame:
    feet = {"1": [0, 600, 1800], "2": [0, 300, 900]}
    return pl.LazyFrame(
        [
            {"vid": vid, "rt": "22", "feet": at, "known_at": T0 + timedelta(minutes=minute)}
            for vid, ats in feet.items()
            for minute, at in enumerate(ats)
        ]
    )


@contract(key=("vid",), columns=lambda n: {"vid": pl.String, f"speed_{n}": pl.Float64, **KNOWN_AT})
def speed(bus_pings: pl.LazyFrame, n: int = 1) -> pl.LazyFrame:
    """Feet a second over the last `n` pings."""
    moved = pl.col("feet").diff(n).over("vid", order_by="known_at")
    return bus_pings.select("vid", (moved / (60 * n)).alias(f"speed_{n}"), "known_at")


@contract(key=("vid",), columns={"vid": pl.String, "eta_s": pl.Float64, **KNOWN_AT})
def eta(speed: pl.LazyFrame, column: str = "speed_1", feet: float = 1200.0) -> pl.LazyFrame:
    """A toy model: seconds to go `feet`, at each bus's newest speed. Eager, as a call to a real one is."""
    newest = speed.sort("known_at").collect().group_by("vid", maintain_order=True).last()
    return newest.lazy().select("vid", eta_s=feet / pl.col(column), known_at="known_at")


SOURCE, SPEED, ETA = block(bus_pings), block(speed), block(eta)


def etas(table):
    return dict(table.sort("vid").select("vid", "eta_s").iter_rows())


# Composing


def test_wiring_a_whole_pipeline_keeps_its_inside_connected():
    copy = (SPEED + ETA).wire(speed="speed_b", eta="eta_b")
    assert [(step.inputs, step.output) for step in copy.steps] == [
        ({"bus_pings": "bus_pings"}, "speed_b"),
        ({"speed": "speed_b"}, "eta_b"),
    ]


def test_blocks_that_share_steps_add_up_to_one_of_each():
    slow = SPEED.wire(speed="slow")
    first, second = SOURCE + SPEED + ETA, SOURCE + SPEED + slow + ETA.wire(speed="slow", eta="eta_slow")

    assert SOURCE + SOURCE == SOURCE and block(speed, speed) == SPEED
    assert first + second == SOURCE + SPEED + ETA + slow + ETA.wire(speed="slow", eta="eta_slow")


@pytest.mark.parametrize("other", [{"feet": 1.0}, {"feet": 1200}, {}], ids=str)
def test_steps_with_other_settings_are_not_merged(other):
    with pytest.raises(ContractError, match="two steps make 'eta'"):
        (block(eta, feet=1200.0) + block(eta, **other)).only("eta")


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
    with pytest.raises(ContractError, match="no step makes 'sped'; did you mean 'speed'?"):
        everything.only("sped")


def test_an_argument_with_a_default_or_a_setting_is_not_wired():
    [step] = block(eta, feet=1.0).steps
    assert (step.inputs, step.settings) == ({"speed": "speed"}, {"feet": 1.0})


def test_a_contract_follows_the_arguments_that_it_names():
    @contract(
        key=lambda levels: levels, columns=lambda levels: {**dict.fromkeys(levels, pl.String), "buses": pl.UInt32}
    )
    def count(bus_pings: pl.LazyFrame, levels: tuple[str, ...]) -> pl.LazyFrame:
        return bus_pings.group_by(levels).agg(buses=pl.col("vid").n_unique())

    assert contract_of(count, {"levels": ("rt", "vid")}).key == ("rt", "vid")
    assert block(count, levels=("rt",)).steps[0].contract.key == ("rt",)
    with pytest.raises(ContractError, match="count: its contract depends on 'levels', which isn't set"):
        block(count)


MISTAKES = {
    "a wiring name the block doesn't have": (
        lambda: SOURCE + SPEED + ETA.wire(sped="speed"),
        "can't wire 'sped': the block has no such input or output; did you mean 'speed'?",
    ),
    "a setting no step has": (
        lambda: SOURCE + block(speed, m=2),
        "can't set 'm': no step in the block has that argument; there are ['bus_pings', 'n']",
    ),
    "a function with no contract": (
        lambda: SOURCE + block(etas),
        "etas has no contract, so it can't be a step",
    ),
}


@pytest.mark.parametrize(("compose", "message"), MISTAKES.values(), ids=MISTAKES)
def test_a_mistake_in_composing_is_an_error(compose, message):
    with pytest.raises(ContractError) as error:
        compose()
    assert str(error.value) == message
