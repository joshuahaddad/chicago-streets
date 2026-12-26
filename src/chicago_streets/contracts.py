"""What a step promises about the table it returns (`Contract`), attached to its function by `contract`.

A step is a plain function whose parameter names say what it needs. `pipeline` puts steps together.
"""

import difflib
import importlib
import inspect
import pkgutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from types import FunctionType, ModuleType
from typing import cast

import polars as pl

from chicago_streets.errors import ChicagoStreetsError

ATTRIBUTE = "__contract__"
# Naive UTC.
TIME = pl.Datetime("us")

type Function = Callable[..., pl.LazyFrame]
type Columns = Mapping[str, pl.DataType | type[pl.DataType]]
# A part of a contract: its value, or a function of the step's arguments, by name, that gives it.
type Part[T] = T | Callable[..., T]


class ContractError(ChicagoStreetsError):
    """A pipeline that can't work, or a step that broke its contract. The message names the step."""


@dataclass(frozen=True, kw_only=True)
class Contract:
    """A table of rows known over time (note 0008).

    `key` says what a row describes: of two rows with the same key, the one with the later `known_at` replaces the
    other.
    """

    key: tuple[str, ...]
    columns: pl.Schema

    def __post_init__(self) -> None:
        if missing := set(self.key) - self.columns.keys():
            raise ContractError(f"its key has {sorted(missing)}, which its columns don't")


@dataclass(frozen=True, kw_only=True)
class Feature(Contract):
    """A table to look up a key's value in, as known at some moment. A row over `max_age` old is not used."""

    max_age: timedelta

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.columns.get("known_at") != TIME:
            raise ContractError(f"it has a max_age, so it needs a column 'known_at' of {TIME}")


@dataclass(frozen=True, kw_only=True)
class Need:
    """What a step needs of one input table: the columns it reads, or that it has exactly this contract.

    With a `key`, that is what a row must describe, and the step reads its columns too. A step is given only the
    columns that it needs.
    """

    key: tuple[str, ...] | None = None
    columns: Columns = field(default_factory=dict[str, pl.DataType | type[pl.DataType]])
    contract: Contract | None = None

    @property
    def names(self) -> list[str]:
        """The columns that the step is given."""
        return [*dict.fromkeys((*(self.key or ()), *self.columns, *(self.contract.columns if self.contract else ())))]


@dataclass(frozen=True, kw_only=True)
class Declaration:
    """What `contract` says of a function: the table it returns, and what it needs to make it right.

    `reach` is how long before a row its inputs must start. `needs` is by parameter, one for each table
    it reads. `trusted` is for a step that can't run on empty tables, or that reads data as well as other steps: its
    contract is checked only when it runs.
    """

    contract: Contract
    reach: timedelta = timedelta(0)
    needs: Mapping[str, Need] = field(default_factory=dict[str, Need])
    trusted: bool = False


def contract[F: Function](
    *,
    key: Part[tuple[str, ...]],
    columns: Part[Columns],
    max_age: Part[timedelta | None] = None,
    reach: Part[timedelta] = timedelta(0),
    needs: Part[Mapping[str, Need]] | None = None,
    trusted: bool = False,
) -> Callable[[F], F]:
    """Attach a `Declaration` to a function, and return the function unchanged. With a `max_age` it is a feature.

    A part can follow the function's arguments: `columns=lambda n: {f"speed_{n}": pl.Float64, ...}`.
    """

    def resolve(arguments: Mapping[str, object]) -> Declaration:
        names, schema = settle(key, arguments), pl.Schema(settle(columns, arguments))
        age = settle(max_age, arguments)
        table = Contract(key=names, columns=schema) if age is None else Feature(key=names, columns=schema, max_age=age)
        return Declaration(
            contract=table,
            reach=settle(reach, arguments),
            needs=settle(needs or {}, arguments),
            trusted=trusted,
        )

    def attach(function: F) -> F:
        setattr(function, ATTRIBUTE, resolve)
        return function

    return attach


def pick(schema: pl.Schema, *names: str) -> Columns:
    """These columns of a table's schema, for a `Need`. A name that it doesn't have is an error."""
    for name in names:
        if name not in schema:
            raise ContractError(f"no column {name!r}{closest(name, schema)}")
    return {name: schema[name] for name in names}


def settle[T](part: Part[T], arguments: Mapping[str, object]) -> T:
    if not callable(part):
        return part
    names = inspect.signature(part).parameters
    if unset := [name for name in names if name not in arguments]:
        raise ContractError(f"its contract depends on {unset[0]!r}, which isn't set")
    return cast(Callable[..., T], part)(**{name: arguments[name] for name in names})


def declaration_of(
    function: Callable[..., object], arguments: Mapping[str, object] | None = None
) -> Declaration | None:
    """What was declared of the function, with these arguments and its defaults for the rest. None when nothing was."""
    resolve = getattr(function, ATTRIBUTE, None)
    if resolve is None:
        return None
    parameters = inspect.signature(function).parameters.items()
    defaults = {name: p.default for name, p in parameters if p.default is not p.empty}
    try:
        return resolve(defaults | dict(arguments or {}))
    except ContractError as error:
        raise ContractError(f"{function.__name__}: {error}") from None


def contract_of(function: Callable[..., object], arguments: Mapping[str, object] | None = None) -> Contract | None:
    """The contract of the table the function returns, or None when it has none."""
    declaration = declaration_of(function, arguments)
    return declaration.contract if declaration else None


def closest(name: str, names: Iterable[str]) -> str:
    """The end of an error about `name`."""
    near = difflib.get_close_matches(name, names, 1, cutoff=0.8)
    return f"; did you mean {near[0]!r}?" if near else f"; there are {sorted(names)}"


def mismatch(columns: pl.Schema, wanted: Columns) -> str | None:
    """What is wrong with the first wanted column that is missing or of another type."""
    for name, dtype in wanted.items():
        if name not in columns:
            return f"no column {name!r}{closest(name, columns)}"
        if columns[name] != dtype:
            return f"{name!r} is {columns[name]}, not {dtype}"
    return None


def difference(found: Contract, wanted: Contract) -> str | None:
    """How the contract that was found isn't the one wanted."""
    if found == wanted:
        return None
    if wrong := mismatch(found.columns, wanted.columns):
        return wrong
    names = [
        name for name in {**vars(found), **vars(wanted)} if getattr(found, name, None) != getattr(wanted, name, None)
    ]
    return ", ".join(f"its {name} is {getattr(found, name, None)}, not {getattr(wanted, name, None)}" for name in names)


def contracted(package: ModuleType) -> list[Function]:
    """Every function with a contract defined in the package's modules, found by importing them all."""
    modules = [
        importlib.import_module(info.name) for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}.")
    ]
    return [
        value
        for module in modules
        for value in vars(module).values()
        if isinstance(value, FunctionType) and hasattr(value, ATTRIBUTE) and value.__module__ == module.__name__
    ]
