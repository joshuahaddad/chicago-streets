"""The explorer's settings, as the environment gives them."""

from pathlib import Path

import pytest

from chicago_streets_explorer.settings import Settings

VARIABLES = (
    "EXPLORER_DATA_DIR",
    "DATABASE_URL",
    "EXPLORER_HOST",
    "EXPLORER_PORT",
    "EXPLORER_QUERY_TIMEOUT_S",
    "EXPLORER_EXPORT_TIMEOUT_S",
)


@pytest.fixture(autouse=True)
def bare_environment(monkeypatch):
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("EXPLORER_DATA_DIR", "/data")


@pytest.mark.parametrize("empty", [False, True])
def test_only_the_data_folder_is_needed(monkeypatch, empty):
    if empty:
        for variable in VARIABLES[1:]:
            monkeypatch.setenv(variable, "")
    assert Settings.from_environment() == Settings(data_dir=Path("/data"))
    assert Settings.from_environment().host == "127.0.0.1"


def test_every_setting_comes_from_its_variable(monkeypatch):
    values = ("/elsewhere", "postgresql://db/x", "192.0.2.1", "8123", "9", "600")
    for variable, value in zip(VARIABLES, values, strict=True):
        monkeypatch.setenv(variable, value)
    assert Settings.from_environment() == Settings(
        data_dir=Path("/elsewhere"),
        database_url="postgresql://db/x",
        host="192.0.2.1",
        port=8123,
        query_timeout_s=9,
        export_timeout_s=600,
    )


@pytest.mark.parametrize("value", ["0", "-5", "1.5", "soon"])
def test_a_limit_that_isnt_a_number_above_zero_stops_the_start(monkeypatch, value):
    monkeypatch.setenv("EXPLORER_QUERY_TIMEOUT_S", value)
    with pytest.raises(SystemExit, match="EXPLORER_QUERY_TIMEOUT_S must be a whole number above 0"):
        Settings.from_environment()


def test_no_data_folder_stops_the_start(monkeypatch):
    monkeypatch.delenv("EXPLORER_DATA_DIR")
    with pytest.raises(SystemExit, match="EXPLORER_DATA_DIR isn't set"):
        Settings.from_environment()
