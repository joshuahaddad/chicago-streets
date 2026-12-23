"""The flags file: one JSON object a line, added to and removed from under a lock."""

import fcntl
import json
import os
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field, field_validator


class Target(BaseModel):
    """What a flag is on: `id` is the thing's ID in URLs, such as 2026-12-17/8270/56430 for a run."""

    type: Literal["run", "stop", "pattern", "ping", "other"]
    id: str = Field(max_length=500)


class NewFlag(BaseModel):
    """A flag as it is posted. `url` is the view it was made in, kept as a path so it opens on any host."""

    kind: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=10_000)
    url: str = Field(max_length=5_000)
    target: Target

    @field_validator("url")
    @classmethod
    def path_only(cls, url: str) -> str:
        """The URL without its scheme and host."""
        path = urlunsplit(urlsplit(url)._replace(scheme="", netloc=""))
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("url must be a path in the explorer, such as /run/2026-12-17/8270/56430")
        return path


class Flag(NewFlag):
    """A stored flag. `created_at` is epoch milliseconds."""

    id: str
    created_at: int


class FlagFile:
    """The flags in one file. Every read and change holds a lock on a file beside it, so none sees half of another."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def locked(self) -> Generator[None]:
        """Hold the lock, between threads and processes."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def lines(self) -> list[Flag]:
        """The stored flags, oldest first. Hold the lock."""
        if not self.path.exists():
            return []
        return [Flag.model_validate_json(line) for line in self.path.read_text().splitlines() if line.strip()]

    def all(self) -> list[Flag]:
        """The stored flags, newest first."""
        with self.locked():
            return self.lines()[::-1]

    def add(self, new: NewFlag, *, created_at: int) -> Flag:
        """Store a flag under a new ID."""
        flag = Flag(id=uuid.uuid4().hex, created_at=created_at, **new.model_dump())
        with self.locked(), self.path.open("a") as file:
            file.write(json.dumps(flag.model_dump()) + "\n")
        return flag

    def delete(self, flag_id: str) -> bool:
        """Remove a flag. False when there is none with that ID."""
        with self.locked():
            flags = self.lines()
            kept = [flag for flag in flags if flag.id != flag_id]
            if len(kept) == len(flags):
                return False
            partial = self.path.with_suffix(f".{os.getpid()}.partial")
            partial.write_text("".join(json.dumps(f.model_dump()) + "\n" for f in kept))
            partial.replace(self.path)
        return True
