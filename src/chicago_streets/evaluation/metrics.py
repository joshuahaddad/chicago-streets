"""A predictor's error against a target, over a DataFrame of predictions that already holds both.

`evaluate` scores one column of predicted times against one column of actual times, so scoring against
departure or arrival, or scoring another predictor, is another pair of column names. The error is the
prediction less the target, in seconds: positive is a prediction late. `horizon` slices rows by how far ahead
each was made, in the bands of `HORIZON_EDGES`: ahead of the time it predicted, or of its target.
"""

import itertools
from collections.abc import Sequence
from datetime import timedelta

import polars as pl

# The horizon bands' edges, in minutes from when a prediction was made to the time it is banded by:
# [0, 2), [2, 5), ...
# The last edge is the horizon past which nothing is scored (note 0007).
HORIZON_EDGES = (0, 2, 5, 10, 20, 30)


def evaluate(df: pl.DataFrame, *, target_col: str, pred_col: str, by: Sequence[str] = ()) -> pl.DataFrame:
    """The error of `pred_col` against `target_col`, two datetime columns, overall or per group of `by`.

    A row where either is null is not scored. Returns one row per group, sorted by `by` (one row when `by` is
    empty): the `by` columns, then `n` scored rows, `mae_s` mean absolute error, `p90_s` 90th percentile of
    the absolute error and `bias_s` mean signed error, in seconds.
    """
    # The error is null where either time is: only the `by` columns and the error are carried past here.
    error = (pl.col(pred_col) - pl.col(target_col)).dt.total_seconds(fractional=True)
    scored = df.select(*by, error_s=error).drop_nulls("error_s")
    metrics = (
        pl.len().alias("n"),
        pl.col("error_s").abs().mean().alias("mae_s"),
        pl.col("error_s").abs().quantile(0.90, interpolation="linear").alias("p90_s"),
        pl.col("error_s").mean().alias("bias_s"),
    )
    if not by:
        return scored.select(metrics)
    return scored.group_by(by).agg(metrics).sort(by)


def horizon(at_col: str, made_col: str = "made_at") -> pl.Expr:
    """The band of `HORIZON_EDGES` that `at_col` less `made_col` falls in, as an Enum in band order.

    `at_col` is the predicted time to band by what the predictor said ("it says 12 minutes: how wrong is that?"),
    which is known when the prediction is made and is the report's banding. It is the target to band by what
    happened: that selects rows on the outcome, and a predictor that stops at a horizon (CTA's at 30 minutes)
    has its late predictions missing from the last bands, which then read as less late than they are.

    A band holds its start and not its end. Null when the horizon is negative, `HORIZON_EDGES[-1]` minutes or
    more, or unknown.
    """
    edges = list(itertools.pairwise(HORIZON_EDGES))
    labels = [f"{start}-{end} min" for start, end in edges]
    bands = pl.Enum(labels)
    ahead = pl.col(at_col) - pl.col(made_col)
    return pl.coalesce(
        pl.when((ahead >= timedelta(minutes=start)) & (ahead < timedelta(minutes=end))).then(pl.lit(label, bands))
        for (start, end), label in zip(edges, labels, strict=True)
    )
