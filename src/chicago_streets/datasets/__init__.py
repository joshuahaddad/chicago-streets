"""Frames to build features, model and evaluate with, read from what the other packages stored."""

import sys

from chicago_streets.contracts import Function, contracted


def sources() -> list[Function]:
    """Every source: a function here with a contract, which a feature asks for by its name."""
    return contracted(sys.modules[__name__])
