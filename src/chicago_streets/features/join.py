"""The features a model names, joined to the moments a prediction is asked for (`with_features`)."""

from collections.abc import Sequence

import polars as pl

from chicago_streets.features import recent_speed
from chicago_streets.features.feature import Feature, as_of

# Every feature defined, for the test that none knows the future. A model names its own, so adding one here changes
# no model's input.
FEATURES = (recent_speed.FEATURE,)


def with_features(database_url: str, asks: pl.DataFrame, features: Sequence[Feature]) -> pl.DataFrame:
    """`asks` with the values of `features` as known at `made_at`, one row an ask, in order.

    An ask has `made_at`, naive UTC, and the key of each of `features`. Only those are loaded, and their columns are
    added in the order given. A training set's asks are a day's; a live request is one row.
    """
    start, end = asks.select(start=pl.col("made_at").min(), end=pl.col("made_at").max()).row(0)
    if start is None:
        raise ValueError("no asks to join features to")
    for feature in features:
        asks = as_of(asks, feature.load(database_url, start - feature.max_age, end), feature)
    return asks
