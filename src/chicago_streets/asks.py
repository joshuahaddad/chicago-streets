"""Pipelines run for the moments a prediction is asked for (`run_asks`): a training set's asks, or a live request's.

    pipeline = DATA + FEATURE + join_features(FEATURE, ASK) + MODEL
    run_asks(pipeline, asks, ["eta"])

Sources are read only as far back as the outputs need.
"""

from collections.abc import Container, Iterable, Mapping
from datetime import timedelta

import polars as pl

from chicago_streets.contracts import ContractError, Feature, mismatch
from chicago_streets.join import ASKS, MADE_AT
from chicago_streets.pipeline import After, Block, check_made

START, END = "start", "end"


def run_asks(
    pipeline: Block,
    asks: pl.DataFrame,
    outputs: Iterable[str],
    *,
    overrides: Mapping[str, pl.DataFrame | pl.LazyFrame] | None = None,
    after: After | None = None,
    check_rows: bool = True,
) -> dict[str, pl.DataFrame]:
    """Compile the pipeline and run it for these asks: the tables named by `outputs`.

    Its steps are given `asks`, `end`, the last `made_at`, and `start`, which is each step's own: as far back as
    the outputs need it to read. `after` and `check_rows` are `Block.compile`'s.

    `overrides` is `Plan.run`'s: a table to use in place of running a step, such as a saved pull. Nothing is read for
    that step, and one that the outputs don't need is an error. A saved table that doesn't cover the asks' times gives
    nulls, not an error. One in place of `joined` is used as it is, so the outputs are for its rows, not for `asks`.
    """
    if wrong := mismatch(asks.schema, MADE_AT):
        raise ContractError(f"can't read asks: {wrong}")
    start, end = asks.select(start=pl.col("made_at").min(), end=pl.col("made_at").max()).row(0)
    if start is None:
        raise ValueError("no asks to run the pipeline for")
    outputs, overrides = list(outputs), overrides or {}
    given = {ASKS: asks, START: start, END: end}
    spans = reaches(pipeline, outputs, overrides)
    started = pipeline.bind(START, lambda step: start - spans.get(step.output, timedelta(0)))
    plan = started.compile(given | {ASKS: asks.clear()}, after=after, check_rows=check_rows)
    check_made([*outputs, *overrides], plan.steps)
    read = {name for step in plan.steps.values() if step.output in spans for name in step.inputs.values()}
    for name in overrides:
        if name not in read and name not in outputs:
            raise ContractError(f"{name!r} is overridden, and nothing that makes {outputs} reads it")
    # The names given here aren't the caller's, so one that nothing reads isn't a mistake of theirs.
    return plan.run(outputs, {name: value for name, value in given.items() if name in read}, overrides=overrides)


def reaches(pipeline: Block, outputs: Iterable[str], overrides: Container[str]) -> dict[str, timedelta]:
    """How long before the first ask the inputs of each step that runs must start.

    The steps that run are those that `outputs` need, less the ones in `overrides` and those that only they need.
    A step's rows go back as far as the steps that read it need, and a feature's at least its `max_age`. Its inputs
    go back by its `reach` more.
    """
    rows = dict.fromkeys(outputs, timedelta(0))
    inputs: dict[str, timedelta] = {}
    for step in reversed(pipeline.ordered()):
        if step.output not in rows or step.output in overrides:
            continue
        age = rows[step.output]
        if isinstance(step.contract, Feature):
            age = max(age, step.contract.max_age)
        inputs[step.output] = age + step.declared.reach
        for name in step.inputs.values():
            rows[name] = max(rows.get(name, timedelta(0)), inputs[step.output])
    return inputs
