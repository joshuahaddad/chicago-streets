"""What a feature is (`Feature`), and the one join that reads its rows (`as_of`)."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import polars as pl


@dataclass(frozen=True, kw_only=True)
class Feature:
    """A feature's definition. `load(database_url, start, end)` gives its rows known from `start` to `end`.

    The rows hold `key`, `values` and `known_at`. A row's values are used until the key's next row, or until they
    are `max_age` old.
    """

    name: str
    key: tuple[str, ...]
    values: tuple[str, ...]
    max_age: timedelta
    load: Callable[[str, datetime, datetime], pl.DataFrame]


def as_of(asks: pl.DataFrame, rows: pl.DataFrame, feature: Feature) -> pl.DataFrame:
    """`asks` with the feature's values as known at each `made_at`: its key's newest row with `known_at` at or before.

    `asks` needs `made_at` and the feature's key; its rows, their order and its other columns stay. The values are
    null when the key has no such row, or its newest is over `max_age` old.
    """
    order = "ask"
    return (
        asks.with_row_index(order)
        .sort("made_at")
        .join_asof(
            rows.select(*feature.key, *feature.values, "known_at").sort("known_at"),
            left_on="made_at",
            right_on="known_at",
            by=feature.key,
            tolerance=feature.max_age,
            check_sortedness=False,
        )
        .sort(order)
        .drop(order, "known_at")
    )
