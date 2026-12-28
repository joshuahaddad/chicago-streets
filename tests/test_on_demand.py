"""Tests for the on-demand features: one row an ask, that none knows the future, and each feature's values."""

import pkgutil
from datetime import date, datetime, timedelta

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from chicago_streets import datasets
from chicago_streets.asks import reaches, run_asks
from chicago_streets.contracts import TIME, Contract, ContractError, Feature, contract_of, contracted, declaration_of
from chicago_streets.datasets.patterns import SCHEMA as PATTERNS
from chicago_streets.datasets.pings import SCHEMA as PINGS
from chicago_streets.features import on_demand, streaming
from chicago_streets.features.on_demand.ping_age import ping_age
from chicago_streets.features.on_demand.stop_position import stop_position
from chicago_streets.join import join_features
from chicago_streets.pipeline import block

T0 = datetime(2026, 11, 20, 14)
ASK = Contract(
    key=("made_at", "vid", "stpid"), columns=pl.Schema({"made_at": TIME, "vid": pl.String, "stpid": pl.String})
)
FEATURES = contracted(on_demand)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def ping(minutes, pdist, *, vid="1", pid=5432, lag_s=0):
    return {
        "vid": vid, "rt": "22", "stsd": date(2026, 11, 20), "stst": 28800, "pid": pid, "pdist": pdist,
        "tmstmp": at(minutes), "known_at": at(minutes) + timedelta(seconds=lag_s),
    }  # fmt: skip


def version(known_at, *stops, pid=5432):
    """The rows of one version of a pattern, from the (stpid, pdist) of its stops in order."""
    return [
        {"pid": pid, "stpid": stpid, "seq": seq, "pdist": pdist, "known_at": known_at}
        for seq, (stpid, pdist) in enumerate(stops, 1)
    ]


# What each source gives here, by its name. A feature that needs one that isn't here fails the tests below.
# Bus 1 passes stop B between its pings. The pattern comes back to B, and changes twice: before the asks, when it
# drops X, and between them, when C moves.
INPUTS = {
    "pings": pl.LazyFrame(
        [
            ping(0, 1000),
            ping(2, 1800),
            ping(1, 100, vid="2"),
            ping(3, 900, vid="2", lag_s=60),
            ping(1, 5, vid="3", pid=7),
        ],
        schema=PINGS,
    ),
    "patterns": pl.LazyFrame(
        [
            *version(at(-9000), ("A", 0.0), ("X", 9000.0), ("C", 9500.0)),
            *version(at(-60), ("A", 0.0), ("B", 1500.0), ("C", 2600.5), ("B", 4800.0)),
            *version(at(3), ("A", 0.0), ("B", 1500.0), ("C", 2700.0), ("B", 4800.0)),
            *version(at(-60), ("A", 0.0), pid=7),
        ],
        schema=PATTERNS,
    ),
}
ASKS = pl.DataFrame(
    [(at(minutes), vid, stpid) for minutes in (1, 2, 4, 20) for vid in ("1", "2", "3", "none") for stpid in "ABCX"],
    schema=ASK.columns,
    orient="row",
)


def values(feature, asks=ASKS, ask=ASK, known=None):
    """The feature's rows for the asks, from the inputs that pass a filter."""
    looked_up = block(*contracted(streaming))
    pipeline = (
        block(*datasets.sources(), database_url="postgresql://unused")
        + looked_up
        + join_features(looked_up, ask)
        + block(feature, ask=ask)
    )
    needed = reaches(pipeline, [feature.__name__], {})
    inputs = {name: rows if known is None else rows.filter(known) for name, rows in INPUTS.items() if name in needed}
    return run_asks(pipeline, asks, [feature.__name__], overrides=inputs)[feature.__name__]


def value(feature, minutes, vid, stpid):
    asks = pl.DataFrame([(at(minutes), vid, stpid)], schema=ASK.columns, orient="row")
    return values(feature, asks).drop(ASK.key).item()


def test_the_features_are_found_one_a_module():
    assert {ping_age, stop_position} <= set(FEATURES)
    modules = [info.name for info in pkgutil.walk_packages(on_demand.__path__, f"{on_demand.__name__}.")]
    assert sorted(feature.__module__ for feature in FEATURES) == sorted(modules)


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.__name__)
def test_a_feature_is_about_an_ask(feature):
    promised = contract_of(feature, {"ask": ASK})
    assert promised.key == ASK.key
    assert set(ASK.key) < promised.columns.keys()
    # It is worked out at `made_at`, so it isn't looked up later: no `known_at` or `max_age`.
    assert "known_at" not in promised.columns
    assert not isinstance(promised, Feature)
    assert declaration_of(feature, {"ask": ASK}).needs["joined"].key == ASK.key


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.__name__)
def test_each_ask_gets_one_row(feature):
    rows = values(feature)
    assert_frame_equal(rows.select(ASK.key), ASKS.select(ASK.key), check_row_order=False)
    assert rows.drop(ASK.key).null_count().sum_horizontal().item() < rows.height


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.__name__)
def test_an_ask_gets_the_same_values_without_what_was_known_after_it(feature):
    everything = values(feature)
    for t in ASKS["made_at"].unique():
        then = pl.col("made_at") == t
        alone = values(feature, ASKS.filter(then), known=pl.col("known_at") <= t)
        assert_frame_equal(alone, everything.filter(then), check_row_order=False)


@pytest.mark.parametrize("feature", FEATURES, ids=lambda feature: feature.__name__)
def test_a_feature_works_for_asks_with_a_longer_key(feature):
    ask = Contract(key=(*ASK.key, "quantile"), columns=pl.Schema({**ASK.columns, "quantile": pl.Float64}))
    asks = ASKS.join(pl.DataFrame({"quantile": [0.5, 0.9]}), how="cross")
    expected = asks.join(values(feature), on=ASK.key)
    assert_frame_equal(values(feature, asks, ask), expected, check_row_order=False)


# ping_age


@pytest.mark.parametrize(("minutes", "vid", "age_s"), [(1, "1", 60), (2, "1", 0), (4, "2", 60), (20, "1", None)])
def test_ping_age_is_the_seconds_since_the_bus_was_there(minutes, vid, age_s):
    assert value(ping_age, minutes, vid, "A") == age_s


# stop_position


@pytest.mark.parametrize(
    ("minutes", "vid", "stpid", "pdist"),
    [
        pytest.param(1, "1", "B", 1500.0, id="the nearer of two visits ahead"),
        pytest.param(2, "1", "B", 4800.0, id="the second visit once the first is passed"),
        pytest.param(2, "1", "A", None, id="a stop the bus has passed"),
        pytest.param(1, "3", "B", None, id="a stop its pattern doesn't have"),
        pytest.param(1, "1", "X", None, id="a stop only an older version has"),
        pytest.param(2, "1", "C", 2600.5, id="the version known when asked"),
        pytest.param(4, "1", "C", 2700.0, id="a newer version once it is known"),
        pytest.param(20, "1", "C", None, id="a bus with no recent ping"),
    ],
)
def test_stop_position_is_the_stop_ahead_as_known_when_asked(minutes, vid, stpid, pdist):
    assert value(stop_position, minutes, vid, stpid) == pdist


def test_stop_position_needs_asks_that_name_a_stop():
    ask = Contract(key=("made_at", "vid"), columns=pl.Schema({"made_at": TIME, "vid": pl.String}))
    with pytest.raises(ContractError, match="stop_position can't read joined: no column 'stpid'"):
        values(stop_position, ASKS.select(ask.key).unique(), ask)
