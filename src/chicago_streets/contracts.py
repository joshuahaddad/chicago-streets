"""What a step promises about the table it returns (`Contract`), attached to its function by `contract`.

A step is a plain function whose parameter names say what it needs, as Hamilton reads them.
"""

import importlib
import pkgutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import FunctionType, ModuleType

import polars as pl

from chicago_streets.errors import ChicagoStreetsError

ATTRIBUTE = "__contract__"
# Naive UTC.
TIME = pl.Datetime("us")

type Function = Callable[..., pl.LazyFrame]
type Columns = Mapping[str, pl.DataType | type[pl.DataType]]


class ContractError(ChicagoStreetsError):
    """A contract that can't hold, or that was broken."""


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
class Declaration:
    """What `contract` says of a function: the table it returns, and what it needs to make it right.

    `reach` is how long before a row its inputs must start.
    """

    contract: Contract
    reach: timedelta


def contract[F: Function](
    *, key: tuple[str, ...], columns: Columns, max_age: timedelta | None = None, reach: timedelta = timedelta(0)
) -> Callable[[F], F]:
    """Attach a `Declaration` to a function, and return the function unchanged. With a `max_age` it is a feature."""
    schema = pl.Schema(columns)
    table = Contract(key=key, columns=schema) if max_age is None else Feature(key=key, columns=schema, max_age=max_age)
    declaration = Declaration(contract=table, reach=reach)

    def attach(function: F) -> F:
        setattr(function, ATTRIBUTE, declaration)
        return function

    return attach


def declaration_of(function: Callable[..., object]) -> Declaration | None:
    """What was declared of the function, or None when nothing was."""
    return getattr(function, ATTRIBUTE, None)


def contract_of(function: Callable[..., object]) -> Contract | None:
    """The contract of the table the function returns, or None when it has none."""
    declaration = declaration_of(function)
    return declaration.contract if declaration else None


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
