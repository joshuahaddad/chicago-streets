"""Pipelines made of blocks: composed with `+`, checked by `Block.compile` before any data is read, then run.

A step's parameter is wired to the step of that name, whichever block it is in, or to the name `Block.wire` gives
it. Hamilton owns the graph: which steps an output needs, their order, and running each once.
"""

import graphlib
import inspect
import sys
import typing
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

import polars as pl
from hamilton import ad_hoc_utils, driver

from chicago_streets.contracts import (
    Contract,
    ContractError,
    Declaration,
    Function,
    closest,
    declaration_of,
    mismatch,
)

# Called after each step of a run with its function, its output's name and the table it made.
type After = Callable[[Function, str, pl.DataFrame], None]


@dataclass(frozen=True, kw_only=True)
class Step:
    """A function in a pipeline."""

    function: Function
    declared: Declaration
    # Not shown: a setting can be a database's URL.
    settings: Mapping[str, object] = field(repr=False)
    # Each other parameter, and the name it is wired to.
    inputs: Mapping[str, str]
    output: str

    @property
    def contract(self) -> Contract:
        return self.declared.contract

    def __str__(self) -> str:
        name = self.function.__name__
        return name if name == self.output else f"{self.output} ({name})"


@dataclass(frozen=True, kw_only=True)
class Block:
    """Steps that go together."""

    steps: tuple[Step, ...]

    def __add__(self, other: "Block") -> "Block":
        """Both blocks' steps, with one of each that are alike."""
        return Block(steps=merge(self.steps + other.steps))

    def wire(self, **names: str) -> "Block":
        """This block with inputs and outputs renamed, old name to new."""
        ports = {name for step in self.steps for name in (*step.inputs.values(), step.output)}
        for name in names.keys() - ports:
            raise ContractError(f"can't wire {name!r}: the block has no such input or output{closest(name, ports)}")
        return Block(
            steps=merge(
                replace(
                    step,
                    inputs={parameter: names.get(name, name) for parameter, name in step.inputs.items()},
                    output=names.get(step.output, step.output),
                )
                for step in self.steps
            )
        )

    def only(self, *outputs: str) -> "Block":
        """The steps that these outputs need."""
        steps = by_output(self.steps)
        check_made(outputs, steps)
        needed, left = set[str](), [*outputs]
        while left:
            name = left.pop()
            if name in steps and name not in needed:
                needed.add(name)
                left.extend(steps[name].inputs.values())
        return Block(steps=tuple(step for step in self.steps if step.output in needed))

    def ordered(self) -> tuple[Step, ...]:
        """The steps, each after the ones it reads."""
        steps = by_output(self.steps)
        reads = {name: step.inputs.values() for name, step in steps.items()}
        try:
            names = [*graphlib.TopologicalSorter(reads).static_order()]
        except graphlib.CycleError as error:
            raise ContractError(f"steps need each other in a circle: {' -> '.join(error.args[1])}") from None
        return tuple(steps[name] for name in names if name in steps)

    def compile(
        self, given: Mapping[str, object] | None = None, *, after: After | None = None, check_rows: bool = True
    ) -> "Plan":
        """Check the whole pipeline without reading data, and give the plan that runs it.

        `given` has an example of each input that `Plan.run` will be handed.

        A run checks each output against its contract, `check_rows` its rows too, then calls `after`.
        """
        given = given or {}
        steps = by_output(self.steps)
        for step in self.steps:
            check_wiring(step, steps, given)
        self.ordered()  # Hamilton would follow a circle round for ever.
        graph = build([hamilton_function(step, after, check_rows) for step in self.steps])
        return Plan(steps=steps, graph=graph)


@dataclass(frozen=True, kw_only=True)
class Plan:
    """A pipeline that passed its checks."""

    steps: Mapping[str, Step]
    graph: driver.Driver

    def run(self, outputs: Iterable[str], given: Mapping[str, object] | None = None) -> dict[str, pl.DataFrame]:
        """The tables named by `outputs`. Only the steps they need are run."""
        outputs = list(outputs)
        check_made(outputs, self.steps)
        tables = self.graph.execute([*outputs], inputs=dict(given or {}))
        return {name: tables[name].collect() for name in outputs}


def block(*functions: Function, **settings: object) -> Block:
    """A block of these functions. A setting is an argument for every one of them that has that parameter.

    A parameter with a setting or a default is never wired, so blocks can't share an `n` by accident.
    """
    parameters = {name for function in functions for name in inspect.signature(function).parameters}
    for name in settings.keys() - parameters:
        raise ContractError(f"can't set {name!r}: no step in the block has that argument{closest(name, parameters)}")
    return Block(steps=merge(make_step(function, settings) for function in functions))


def make_step(function: Function, settings: Mapping[str, object]) -> Step:
    parameters = inspect.signature(function).parameters
    settings = {name: value for name, value in settings.items() if name in parameters}
    declared = declaration_of(function, settings)
    if declared is None:
        raise ContractError(f"{function.__name__} has no contract, so it can't be a step")
    inputs = {name: name for name, p in parameters.items() if name not in settings and p.default is p.empty}
    return Step(function=function, declared=declared, settings=settings, inputs=inputs, output=function.__name__)


def merge(steps: Iterable[Step]) -> tuple[Step, ...]:
    kept: list[Step] = []
    for step in steps:
        if not any(alike(step, other) for other in kept):
            kept.append(step)
    return tuple(kept)


def alike(one: Step, other: Step) -> bool:
    return (
        (one.function, one.declared, one.inputs, one.output)
        == (other.function, other.declared, other.inputs, other.output)
        and one.settings.keys() == other.settings.keys()
        and all(same(value, other.settings[name]) for name, value in one.settings.items())
    )


def same(one: object, other: object) -> bool:
    if one is other:
        return True
    try:
        return type(one) is type(other) and bool(one == other)
    except (TypeError, ValueError):  # Two tables, or arrays, compare value by value.
        return False


def by_output(steps: Iterable[Step]) -> dict[str, Step]:
    makers: dict[str, Step] = {}
    for step in steps:
        name = step.output
        if name in makers:
            both = " and ".join(f"{s.function.__module__}.{s.function.__name__}" for s in (makers[name], step))
            raise ContractError(f"two steps make {name!r}, {both}; rename one with .wire({name}=...)")
        makers[name] = step
    return makers


def check_made(outputs: Iterable[str], steps: Mapping[str, Step]) -> None:
    for name in outputs:
        if name not in steps:
            raise ContractError(f"no step makes {name!r}{closest(name, steps)}")


def check_wiring(step: Step, steps: Mapping[str, Step], given: Mapping[str, object]) -> None:
    if step.output in given:
        raise ContractError(f"{step.output!r} is given, and {step} makes it too")
    names = {*steps, *given}
    for name in step.inputs.values():
        if name not in names:
            others = names - {step.output}
            raise ContractError(f"{step} needs {name!r}, which no step makes and isn't given{closest(name, others)}")


def check_promise(step: Step, rows: pl.DataFrame) -> None:
    promised = step.contract.columns
    if wrong := mismatch(rows.schema, promised):
        raise ContractError(f"{step} breaks its contract: {wrong}")
    if extra := rows.schema.keys() - promised.keys():
        raise ContractError(f"{step} breaks its contract: it doesn't name the columns {sorted(extra)}")


def check_unique(step: Step, rows: pl.DataFrame) -> None:
    row = [name for name in rows.columns if name in (*step.contract.key, "known_at")]
    if repeated := rows.height - rows.n_unique(row):
        raise ContractError(f"{step} breaks its contract: {repeated} rows repeat another's {row}")


def hamilton_function(step: Step, after: After | None, check_rows: bool) -> Function:
    """The step as Hamilton reads it: named by its output, with a parameter for each input it is wired to."""

    def call(**values: object) -> pl.LazyFrame:
        inputs = {parameter: values[name] for parameter, name in step.inputs.items()}
        rows = step.function(**step.settings, **inputs).lazy().collect()
        check_promise(step, rows)
        if check_rows:
            check_unique(step, rows)
        if after:
            after(step.function, step.output, rows)
        return rows.lazy()

    types = typing.get_type_hints(step.function)
    parameters = {
        name: inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=types.get(parameter, typing.Any))
        for parameter, name in step.inputs.items()
    }
    call.__name__ = step.output
    call.__doc__ = step.function.__doc__
    call.__annotations__ = {name: p.annotation for name, p in parameters.items()} | {"return": pl.LazyFrame}
    call.__dict__["__signature__"] = inspect.Signature(list(parameters.values()))
    return call


def build(functions: Iterable[Function]) -> driver.Driver:
    module = ad_hoc_utils.create_temporary_module(*functions)
    try:
        return driver.Builder().with_modules(module).build()
    except ValueError as error:  # A parameter whose Python type isn't its input's.
        raise ContractError(str(error)) from error
    finally:
        # Hamilton finds the module here while it builds, and never again.
        del sys.modules[module.__name__]
