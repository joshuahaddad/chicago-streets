"""Tests for the sources in chicago_streets.datasets: each gives its contract's table, and features can use it."""

import sys
from datetime import datetime

import pytest
from conftest import contracted, modules_in

from chicago_streets import datasets, join
from chicago_streets.contracts import contract_of


@pytest.mark.parametrize("source", contracted(modules_in(datasets)), ids=lambda source: source.__name__)
def test_a_source_gives_the_columns_of_its_contract_and_with_features_has_it(source, database):
    rows = source(database_url=database, start=datetime(2026, 11, 20), end=datetime(2026, 11, 21))

    assert rows.collect_schema() == contract_of(source).columns
    assert sys.modules[source.__module__] in join.SOURCES
