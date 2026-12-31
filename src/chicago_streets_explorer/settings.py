"""The explorer's settings, read from the environment in one place."""

import os
from dataclasses import dataclass
from pathlib import Path

from chicago_streets.database.connection import DATABASE_URL_VARIABLE


@dataclass(frozen=True, kw_only=True)
class Settings:
    """Where the files are, where to listen, and how long the database may take.

    `database_url` is only needed by the exporter, Live and a run's CTA predictions.
    """

    data_dir: Path
    database_url: str | None = None
    host: str = "127.0.0.1"
    port: int = 8000
    query_timeout_s: int = 5
    export_timeout_s: int = 120

    @classmethod
    def from_environment(cls) -> "Settings":
        """The settings in the environment. A missing EXPLORER_DATA_DIR ends the process with a message."""
        data_dir = os.environ.get("EXPLORER_DATA_DIR")
        if not data_dir:
            raise SystemExit("EXPLORER_DATA_DIR isn't set: it is the folder the exported days are in.")
        return cls(
            data_dir=Path(data_dir),
            database_url=os.environ.get(DATABASE_URL_VARIABLE) or None,
            host=os.environ.get("EXPLORER_HOST") or cls.host,
            port=whole_number("EXPLORER_PORT", cls.port),
            query_timeout_s=whole_number("EXPLORER_QUERY_TIMEOUT_S", cls.query_timeout_s),
            export_timeout_s=whole_number("EXPLORER_EXPORT_TIMEOUT_S", cls.export_timeout_s),
        )


def whole_number(variable: str, default: int) -> int:
    """The number in `variable`, or `default` when it is unset or empty. Anything below 1 ends the process.

    Postgres reads a time limit of 0 as no limit at all, so 0 is refused too.
    """
    text = os.environ.get(variable)
    if not text:
        return default
    if not text.isdecimal() or int(text) < 1:
        raise SystemExit(f"{variable} must be a whole number above 0, not {text!r}.")
    return int(text)
