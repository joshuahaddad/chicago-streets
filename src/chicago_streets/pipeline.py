"""Pipelines made of blocks: composed with `+`, checked by `Block.compile` before any data is read, then run.

A step's parameter is wired to the step of that name, whichever block it is in, or to the name `Block.rename`
gives it. Hamilton owns the graph: which steps an output needs, their order, and running each once.
"""

import graphlib
import inspect
import re
import sys
import typing
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field, replace

import polars as pl
from hamilton import ad_hoc_utils, driver
from hamilton.function_modifiers.base import NodeTransformLifecycle

from chicago_streets.contracts import (
    Contract,
    ContractError,
    Declaration,
    Function,
    Need,
    closest,
    declaration_of,
    difference,
    mismatch,
)

# Called after each step of a run with its function, its output's name and the table it made.
type After = Callable[[Function, str, pl.DataFrame], None]
type Table = pl.DataFrame | pl.LazyFrame
# The same for `isinstance`, which can't take a `type` alias.
TABLE = (pl.DataFrame, pl.LazyFrame)


@dataclass(frozen=True, kw_only=True)
class Step:
    """A function in a pipeline."""

    function: Function
    declared: Declaration
    # With the function's defaults for those not given. Not shown: a setting can be a database's URL.
    settings: Mapping[str, object] = field(repr=False)
    # Each other parameter, and the name it is wired to.
    inputs: Mapping[str, str]
    output: str
    # The step an input must be, by parameter: the same function and settings, under any name.
    made_from: Mapping[str, "Step"] = field(default_factory=dict[str, "Step"], repr=False)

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

    def __repr__(self) -> str:
        """Each step with the names it reads, then the names that no step here makes."""
        if not self.steps:
            return "an empty block"
        width = max(len(str(step)) for step in self.steps)
        lines = [f"{step!s:<{width}}  reads {', '.join(step.inputs.values()) or 'nothing'}" for step in self.steps]
        made = {step.output for step in self.steps}
        needed = dict.fromkeys(name for step in self.steps for name in step.inputs.values() if name not in made)
        return "\n".join([*lines, f"needs from outside: {', '.join(needed) or 'nothing'}"])

    def __add__(self, other: "Block") -> "Block":
        """Both blocks' steps, with one of each that are alike."""
        return Block(steps=merge(self.steps + other.steps))

    def rename(self, names: Mapping[str, str]) -> "Block":
        """This block with inputs and outputs renamed, old name to new."""
        ports = {name for step in self.steps for name in (*step.inputs.values(), step.output)}
        for name in names.keys() - ports:
            raise ContractError(f"can't rename {name!r}: the block has no such input or output{closest(name, ports)}")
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

    def bind(self, name: str, value: Callable[[Step], object]) -> "Block":
        """This block with the input `name` made a setting of each step that reads it: `value` of the step."""

        def bound(step: Step) -> Step:
            settings = {parameter: value(step) for parameter, wired in step.inputs.items() if wired == name}
            inputs = {parameter: wired for parameter, wired in step.inputs.items() if wired != name}
            return replace(step, settings={**step.settings, **settings}, inputs=inputs)

        return Block(steps=tuple(bound(step) for step in self.steps))

    def only(self, *outputs: str) -> "Block":
        """The steps that these outputs need."""
        steps = by_output(self.steps)
        check_made(outputs, steps)
        names = needed(outputs, steps)
        return Block(steps=tuple(step for step in self.steps if step.output in names))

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

        `given` has an example of each input that `Plan.run` will be handed. A step that reads other steps is run on
        empty tables of their contracts, so polars works out its columns and types. One that reads none is taken for
        a data source, and isn't run.

        A run checks each output against its contract, `check_rows` its rows too, then calls `after`.
        """
        given = given or {}
        steps = by_output(self.steps)
        for step in self.steps:
            check_wiring(step, steps, given)
        self.ordered()  # Hamilton would follow a circle round for ever.
        graph = build([hamilton_function(step, after, check_rows) for step in self.steps])
        for step in self.steps:
            check_needs(step, steps, given)
            check_body(step, steps, given)
        return Plan(steps=steps, graph=graph, check_rows=check_rows)


@dataclass(frozen=True, kw_only=True)
class Plan:
    """A pipeline that passed its checks."""

    steps: Mapping[str, Step]
    graph: driver.Driver
    check_rows: bool

    def run(
        self,
        outputs: Iterable[str],
        given: Mapping[str, object] | None = None,
        *,
        overrides: Mapping[str, Table] | None = None,
    ) -> dict[str, pl.DataFrame]:
        """The tables named by `outputs`. Only the steps they need are run.

        `overrides` has a table to use in place of running a step, by the step's output. It is checked as the step's
        own table would be, and `after` isn't called for it. One that the outputs don't need, given the others, is an
        error.
        """
        outputs, given, overrides = list(outputs), given or {}, overrides or {}
        check_made([*outputs, *overrides], self.steps)
        check_read(given, self.steps)
        used = needed(outputs, self.steps, overrides)
        for name in overrides:
            if name not in used:
                raise ContractError(f"{name!r} is overridden, and the outputs {outputs} don't need it")
        replaced = {name: self.replacement(name, table) for name, table in overrides.items()}
        tables = self.graph.execute([*outputs], inputs=dict(given), overrides=replaced)
        return {name: tables[name].collect() for name in outputs}

    def replacement(self, name: str, table: Table) -> pl.LazyFrame:
        try:
            return checked(self.steps[name], table, self.check_rows).lazy()
        except ContractError as error:
            raise ContractError(f"can't override {name!r}: {error}") from None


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
    defaults = {name: p.default for name, p in parameters.items() if p.default is not p.empty}
    settings = defaults | {name: value for name, value in settings.items() if name in parameters}
    declared = declaration_of(function, settings)
    if declared is None:
        raise ContractError(f"{function.__name__} has no contract, so it can't be a step")
    if decorated_by_hamilton(function):
        raise ContractError(f"{function.__name__} has a Hamilton decorator, which a pipeline would ignore")
    inputs = {name: name for name in parameters if name not in settings}
    return Step(function=function, declared=declared, settings=settings, inputs=inputs, output=function.__name__)


def decorated_by_hamilton(function: Function) -> bool:
    """Hamilton's decorators only add themselves to a list on the function, one list for each kind of decorator."""
    lists = [value for value in vars(function).values() if isinstance(value, list)]
    return any(isinstance(item, NodeTransformLifecycle) for items in lists for item in items)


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
        and one.made_from.keys() == other.made_from.keys()
        and all(alike(step, other.made_from[name]) for name, step in one.made_from.items())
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
            raise ContractError(f"two steps make {name!r}, {both}; rename one with .rename({{{name!r}: ...}})")
        makers[name] = step
    return makers


def needed(outputs: Iterable[str], steps: Mapping[str, Step], overrides: Container[str] = ()) -> set[str]:
    """These outputs and those of the steps they need. An overridden step needs no other."""
    names, left = set[str](), [*outputs]
    while left:
        name = left.pop()
        if name in steps and name not in names:
            names.add(name)
            if name not in overrides:
                left.extend(steps[name].inputs.values())
    return names


def check_made(outputs: Iterable[str], steps: Mapping[str, Step]) -> None:
    for name in outputs:
        if name not in steps:
            raise ContractError(f"no step makes {name!r}{closest(name, steps)}")


def check_read(given: Iterable[str], steps: Mapping[str, Step]) -> None:
    read = {name for step in steps.values() for name in step.inputs.values()}
    for name in given:
        if name in steps:
            raise ContractError(f"{name!r} is given, and {steps[name]} makes it; to replace it, pass it in overrides")
        if name not in read:
            raise ContractError(f"{name!r} is given, and no step reads it{closest(name, read - steps.keys())}")


def check_wiring(step: Step, steps: Mapping[str, Step], given: Mapping[str, object]) -> None:
    if step.output in given:
        raise ContractError(f"{step.output!r} is given, and {step} makes it too")
    names = {*steps, *given}
    for name in step.inputs.values():
        if name not in names:
            others = names - {step.output}
            raise ContractError(f"{step} needs {name!r}, which no step makes and isn't given{closest(name, others)}")


def check_needs(step: Step, steps: Mapping[str, Step], given: Mapping[str, object]) -> None:
    for parameter, name in step.inputs.items():
        need = step.declared.needs.get(parameter)
        if (name in steps or isinstance(given.get(name), TABLE)) and not (need and need.names):
            raise ContractError(
                f"{step} doesn't say what it reads of {steps.get(name, name)}: "
                f"add needs={{{parameter!r}: Need(columns=...)}} to its contract"
            )
    for parameter, need in step.declared.needs.items():
        name = step.inputs.get(parameter, "")
        table = given.get(name)
        if name in steps:
            columns = steps[name].contract.columns
            check_contract(step, need, steps[name])
            if parameter in step.made_from:
                check_maker(step, step.made_from[parameter], steps[name])
        elif not isinstance(table, TABLE):
            raise ContractError(f"{step} has a need of {parameter!r}, which isn't a table that is made or given")
        elif need.key is not None or need.contract is not None:
            raise ContractError(f"{step} needs a key of {name}, which is given, so it has no contract that names one")
        else:
            columns = table.lazy().collect_schema()
        if wrong := mismatch(columns, need.columns):
            raise ContractError(f"{step} can't read {steps.get(name, name)}: {wrong}")


def check_contract(step: Step, need: Need, maker: Step) -> None:
    key = maker.contract.key
    if need.key is not None and set(need.key) != set(key):
        raise ContractError(f"{step} needs one {need.key} a row from {maker}, which has one {key} a row")
    if need.contract is not None and (wrong := difference(maker.contract, need.contract)):
        raise ContractError(f"{step} was made for another {maker}: {wrong}")


def check_maker(step: Step, wanted: Step, maker: Step) -> None:
    """Two variants of a step can have one contract, so it can't tell them apart."""
    if maker.function != wanted.function:
        found, other = (f"{f.__module__}.{f.__name__}" for f in (maker.function, wanted.function))
        raise ContractError(f"{step} was made for another {maker}: it is made by {found}, not {other}")
    # What only the maker has set was an input when the other was made, such as a source's `start`.
    for name, value in wanted.settings.items():
        if name not in maker.settings or not same(maker.settings[name], value):
            raise ContractError(f"{step} was made for another {maker}: its {name!r} has another value")


def check_body(step: Step, steps: Mapping[str, Step], given: Mapping[str, object]) -> None:
    sources = {parameter: steps[name] for parameter, name in step.inputs.items() if name in steps}
    if step.declared.trusted or not sources:
        return
    tables = {source.output: pl.LazyFrame(schema=source.contract.columns) for source in sources.values()}
    read = f"{step} can't read {', '.join(map(str, sources.values()))}"
    try:
        # Collected, not only resolved: polars finds some wrong types, such as text > number, only when it runs.
        rows = step.function(**step.settings, **read_inputs(step, {**given, **tables})).lazy().collect()
    except pl.exceptions.ColumnNotFoundError as error:
        name = re.search(r"column:? [\"'](.+?)[\"']", str(error))
        columns = {column for table in sources.values() for column in table.contract.columns}
        if name and name[1] in columns:
            problem = f"it reads {name[1]!r}, which its needs don't name"
        else:
            problem = f"no column {name[1]!r}{closest(name[1], columns)}" if name else first_line(error)
        raise ContractError(f"{read}: {problem}") from error
    except Exception as error:
        raise ContractError(f"{read}: {type(error).__name__}: {first_line(error)}") from error
    check_promise(step, rows)


def read_inputs(step: Step, values: Mapping[str, object]) -> dict[str, object]:
    """The step's inputs by parameter, each table with only the columns that the step needs."""
    inputs = {parameter: values[name] for parameter, name in step.inputs.items()}
    for parameter, need in step.declared.needs.items():
        table = inputs[parameter]
        if isinstance(table, TABLE):
            inputs[parameter] = table.select(need.names)
    return inputs


def first_line(error: Exception) -> str:
    """The error without the query plan polars adds."""
    return str(error).partition("\n")[0]


def checked(step: Step, table: Table, check_rows: bool) -> pl.DataFrame:
    """The step's table, collected, once it has kept to the step's contract."""
    rows = table.lazy().collect()
    check_promise(step, rows)
    if check_rows:
        check_unique(step, rows)
    return rows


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
        rows = checked(step, step.function(**step.settings, **read_inputs(step, values)), check_rows)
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
