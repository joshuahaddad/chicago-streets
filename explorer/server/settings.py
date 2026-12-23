"""The explorer's settings, read from the environment in one place."""

import os
from dataclasses import dataclass
from pathlib import Path

from chicago_streets.database.connection import DATABASE_URL_VARIABLE


@dataclass(frozen=True, kw_only=True)
class Settings:
    """Where the files are and where to listen. `database_url` is only needed by the exporter and Live."""

    data_dir: Path
    database_url: str | None = None
    host: str = "127.0.0.1"
    port: int = 8000

    @classmethod
    def from_environment(cls) -> "Settings":
        """The settings in the environment. A missing EXPLORER_DATA_DIR ends the process with a message."""
        data_dir = os.environ.get("EXPLORER_DATA_DIR")
        if not data_dir:
            raise SystemExit("EXPLORER_DATA_DIR isn't set: it is the folder the exported days are in.")
        return cls(
            data_dir=Path(data_dir),
            database_url=os.environ.get(DATABASE_URL_VARIABLE) or None,
            host=os.environ.get("EXPLORER_HOST", cls.host),
            port=int(os.environ.get("EXPLORER_PORT", cls.port)),
        )
