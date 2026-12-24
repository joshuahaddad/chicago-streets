"""Every feature (`FEATURES`), joined to the moments a prediction is asked for (`with_features`)."""

import polars as pl

from chicago_streets.features import recent_speed
from chicago_streets.features.feature import as_of

FEATURES = (recent_speed.FEATURE,)


def with_features(database_url: str, asks: pl.DataFrame) -> pl.DataFrame:
    """`asks` with every feature's values as known at `made_at`, one row an ask, in order.

    An ask is a bus on a route at a moment: `vid`, `rt` and `made_at`, naive UTC. A training set's asks are a day's;
    a live request is one row.
    """
    start, end = asks.select(start=pl.col("made_at").min(), end=pl.col("made_at").max()).row(0)
    if start is None:
        raise ValueError("no asks to join features to")
    for feature in FEATURES:
        asks = as_of(asks, feature.load(database_url, start - feature.max_age, end), feature)
    return asks
