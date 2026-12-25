"""Pipelines run for the moments a prediction is asked for (`run_asks`): a training set's asks, or a live request's.

    pipeline = DATA + FEATURE + join_features(FEATURE, ASK) + MODEL
    run_asks(pipeline, asks, ["eta"])

Sources are read only as far back as the outputs need.
"""

from collections.abc import Iterable
from datetime import timedelta

import polars as pl

from chicago_streets.contracts import ContractError, Feature, mismatch
from chicago_streets.join import ASKS, MADE_AT
from chicago_streets.pipeline import After, Block

START, END = "start", "end"


def run_asks(
    pipeline: Block, asks: pl.DataFrame, outputs: Iterable[str], *, after: After | None = None, check_rows: bool = True
) -> dict[str, pl.DataFrame]:
    """Compile the pipeline and run it for these asks: the tables named by `outputs`.

    Its steps are given `asks`, `end`, the last `made_at`, and `start`, which is each step's own: as far back as
    the outputs need it to read. `after` and `check_rows` are `Block.compile`'s.
    """
    if wrong := mismatch(asks.schema, MADE_AT):
        raise ContractError(f"can't read asks: {wrong}")
    start, end = asks.select(start=pl.col("made_at").min(), end=pl.col("made_at").max()).row(0)
    if start is None:
        raise ValueError("no asks to run the pipeline for")
    outputs = list(outputs)
    given = {ASKS: asks, START: start, END: end}
    spans = reaches(pipeline, outputs)
    started = pipeline.bind(START, lambda step: start - spans.get(step.output, timedelta(0)))
    plan = started.compile(given | {ASKS: asks.clear()}, after=after, check_rows=check_rows)
    return plan.run(outputs, given)


def reaches(pipeline: Block, outputs: Iterable[str]) -> dict[str, timedelta]:
    """How long before the first ask the inputs of each step that `outputs` need must start.

    A step's rows go back as far as the steps that read it need, and a feature's at least its `max_age`. Its inputs
    go back by its `reach` more.
    """
    rows = dict.fromkeys(outputs, timedelta(0))
    inputs: dict[str, timedelta] = {}
    for step in reversed(pipeline.ordered()):
        if step.output not in rows:
            continue
        age = rows[step.output]
        if isinstance(step.contract, Feature):
            age = max(age, step.contract.max_age)
        inputs[step.output] = age + step.declared.reach
        for name in step.inputs.values():
            rows[name] = max(rows.get(name, timedelta(0)), inputs[step.output])
    return inputs
