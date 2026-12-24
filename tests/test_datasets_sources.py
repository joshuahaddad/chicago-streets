"""Tests for the sources in chicago_streets.datasets: one a module, and each gives its contract's table."""

from collections import Counter
from datetime import datetime

import pytest

from chicago_streets import datasets
from chicago_streets.contracts import contract_of, contracted
from chicago_streets.datasets.pings import pings

SOURCES = contracted(datasets)


def test_a_module_has_one_source():
    assert pings in SOURCES
    assert [module for module, n in Counter(source.__module__ for source in SOURCES).items() if n > 1] == []


@pytest.mark.parametrize("source", SOURCES, ids=lambda source: source.__name__)
def test_a_source_gives_the_columns_of_its_contract(source, database):
    rows = source(database_url=database, start=datetime(2026, 11, 20), end=datetime(2026, 11, 21))

    assert rows.collect_schema() == contract_of(source).columns
