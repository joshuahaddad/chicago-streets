"""Features joined to the moments a prediction is asked for (`join_features`), as a step of a pipeline.

An ask is one of those moments: `made_at`, and what it is about, such as a bus and a stop.
"""

from collections.abc import Mapping

import polars as pl

from chicago_streets.contracts import TIME, Contract, ContractError, Declaration, Feature, Need, mismatch
from chicago_streets.pipeline import Block, Step

ASKS = "asks"
MADE_AT = {"made_at": TIME}


def as_of(asks: pl.DataFrame, rows: pl.LazyFrame, feature: Feature) -> pl.DataFrame:
    """`asks` with a feature's values as known at each `made_at`: its key's newest row with `known_at` at or before.

    `asks` needs `made_at` and the feature's key; its rows, their order and its other columns stay. The values are
    null when the key has no such row, or its newest is over `max_age` old.
    """
    order = "ask"
    return (
        asks.lazy()
        .with_row_index(order)
        .sort("made_at")
        .join_asof(
            rows.select(feature.columns.names()).sort("known_at"),
            left_on="made_at",
            right_on="known_at",
            by=feature.key,
            tolerance=feature.max_age,
            check_sortedness=False,
        )
        .sort(order)
        .drop(order, "known_at")
        .collect()
    )


def join_features(features: Block, asks: Contract) -> Block:
    """A step, `joined`, that gives the asks with the values of each feature in `features` as known at `made_at`.

    `asks` is what the asks are: its key tells two of them apart, and is the key of `joined`. Its columns have
    `made_at` and the key of each feature. A column of the asks that it doesn't name is left out.
    """
    if wrong := mismatch(asks.columns, MADE_AT):
        raise ContractError(f"features can't be joined to the asks: {wrong}")
    contracts = {step.output: step.contract for step in features.steps if isinstance(step.contract, Feature)}
    if not contracts:
        raise ContractError(f"no feature to join, a step with a max_age, in {[step.output for step in features.steps]}")
    read = {name for step in features.steps for name in step.inputs.values()}
    for step in features.steps:
        if step.output not in contracts and step.output not in read:
            raise ContractError(
                f"{step} can't be joined: it isn't a feature, as its contract has no max_age, "
                "and no step in the block reads it"
            )
    columns, origin = dict(asks.columns), dict.fromkeys(asks.columns, ASKS)
    for feature, contract in contracts.items():
        if wrong := mismatch(asks.columns, {name: contract.columns[name] for name in contract.key}):
            raise ContractError(f"{feature} can't be joined to the asks: {wrong}")
        for name in contract.columns:
            if name in (*contract.key, "known_at"):
                continue
            if name in origin:
                raise ContractError(f"{feature} can't be joined: {origin[name]} has a column {name!r} too")
            columns[name], origin[name] = contract.columns[name], feature
    # The contracts are the step's settings, not a closure's, so two joins of the same features are alike.
    step = Step(
        function=joined,
        declared=Declaration(
            contract=Contract(key=asks.key, columns=pl.Schema(columns)),
            needs={ASKS: Need(columns=asks.columns), **{name: Need(contract=c) for name, c in contracts.items()}},
        ),
        settings={"columns": tuple(asks.columns), "features": contracts},
        inputs={name: name for name in (ASKS, *contracts)},
        output=joined.__name__,
        made_from={step.output: step for step in features.steps if step.output in contracts},
    )
    return Block(steps=(step,))


def joined(
    asks: pl.DataFrame, columns: tuple[str, ...], features: Mapping[str, Feature], **tables: pl.LazyFrame
) -> pl.LazyFrame:
    asks = asks.select(columns)
    for name, feature in features.items():
        asks = as_of(asks, tables[name], feature)
    return asks.lazy()
