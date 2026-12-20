"""Tests for chicago_streets.database.connection: the one way a process connects to Postgres."""

import psycopg
import pytest

from chicago_streets.database.connection import connect


def test_a_connection_is_open_and_autocommit(database: str) -> None:
    with connect(database) as conn:
        assert conn.autocommit
        assert conn.execute("SELECT current_database()").fetchone() is not None


def test_a_database_that_cannot_be_reached_raises_operational_error() -> None:
    with pytest.raises(psycopg.OperationalError):
        connect("postgresql://user@127.0.0.1:1/db?connect_timeout=1")
