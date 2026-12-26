"""Pipelines made of blocks, composed with `+`.

A step's parameter is wired to the step of that name, whichever block it is in, or to the name `Block.wire` gives
it.
"""

import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from chicago_streets.contracts import (
    Contract,
    ContractError,
    Declaration,
    Function,
    closest,
    declaration_of,
)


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
