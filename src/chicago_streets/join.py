"""The features a model names, joined to the moments a prediction is asked for (`with_features`)."""

import sys
from collections.abc import Callable, Sequence

import polars as pl
from hamilton import ad_hoc_utils, driver

from chicago_streets import datasets
from chicago_streets.contracts import Contract, contract_of

type Feature = Callable[..., pl.LazyFrame]


def as_of(asks: pl.DataFrame, rows: pl.LazyFrame, contract: Contract) -> pl.DataFrame:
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
            rows.select(contract.columns.names()).sort("known_at"),
            left_on="made_at",
            right_on="known_at",
            by=contract.key,
            tolerance=contract.max_age,
            check_sortedness=False,
        )
        .sort(order)
        .drop(order, "known_at")
        .collect()
    )


def with_features(database_url: str, asks: pl.DataFrame, features: Sequence[Feature]) -> pl.DataFrame:
    """`asks` with the values of `features` as known at `made_at`, one row an ask, in order.

    An ask has `made_at`, naive UTC, and the key of each of `features`. Only those are worked out, and their columns
    are added in the order given. A training set's asks are a day's; a live request is one row.
    """
    start, end = asks.select(start=pl.col("made_at").min(), end=pl.col("made_at").max()).row(0)
    if start is None:
        raise ValueError("no asks to join features to")
    module = ad_hoc_utils.create_temporary_module(*dict.fromkeys([*datasets.sources(), *features]))
    try:
        graph = driver.Builder().with_modules(module).build()
    finally:
        del sys.modules[module.__name__]
    for feature in features:
        contract = contract_of(feature)
        if contract is None or contract.max_age is None:
            raise ValueError(f"{feature.__name__} is not a feature: it has no contract with a max_age")
        # One pull a feature: a day-old batch row doesn't make a feature of the last 10 minutes read a day of pings.
        span = {"start": start - contract.max_age - contract.reach, "end": end}
        rows = graph.execute([feature.__name__], inputs={"database_url": database_url, **span})[feature.__name__]
        asks = as_of(asks, rows, contract)
    return asks
