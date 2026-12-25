"""What a step promises about the table it returns (`Contract`), attached to its function by `contract`.

A step is a plain function whose parameter names say what it needs, as Hamilton reads them.
"""

import importlib
import pkgutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import ModuleType

import polars as pl

ATTRIBUTE = "__contract__"


@dataclass(frozen=True, kw_only=True)
class Contract:
    """A table of rows known over time (note 0008).

    `key` says what a row describes: of two rows with the same key, the one with the later `known_at` replaces the
    other. `columns` is every column, the key and `known_at` included. A feature also has `max_age`, how old a row
    can be and still be used, and `reach`, how long before a row its inputs must start for its value to be right.
    `build` is the step that makes a service day's rows, for a feature that is stored.
    """

    key: tuple[str, ...]
    columns: pl.Schema
    max_age: timedelta | None = None
    reach: timedelta = timedelta(0)
    build: Callable[..., pl.LazyFrame] | None = None


def contract[F: Callable[..., object]](
    *,
    key: tuple[str, ...],
    columns: Mapping[str, pl.DataType | type[pl.DataType]],
    max_age: timedelta | None = None,
    reach: timedelta = timedelta(0),
    build: Callable[..., pl.LazyFrame] | None = None,
) -> Callable[[F], F]:
    """Attach a `Contract` to a function, and return the function unchanged."""
    attached = Contract(key=key, columns=pl.Schema(columns), max_age=max_age, reach=reach, build=build)

    def attach(function: F) -> F:
        setattr(function, ATTRIBUTE, attached)
        return function

    return attach


def contract_of(function: Callable[..., object]) -> Contract | None:
    """The function's contract, or None when it has none."""
    return getattr(function, ATTRIBUTE, None)


def contracted(package: ModuleType) -> list[Callable[..., object]]:
    """Every function with a contract defined in the package's modules, found by importing them all."""
    modules = [
        importlib.import_module(info.name) for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}.")
    ]
    return [
        value
        for module in modules
        for value in vars(module).values()
        if callable(value) and contract_of(value) and value.__module__ == module.__name__
    ]
