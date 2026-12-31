"""Reading the exported files, lazily: a view filters a scan before collecting it, and only those rows are read."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import polars as pl
from fastapi import Depends, Request

from chicago_streets_explorer.manifest import Manifest

type DayFile = Literal["pings", "labels", "runs", "missing_trips"]
type SharedFile = Literal["pattern_versions", "pattern_points"]


class NotExported(LookupError):
    """Something asked for isn't in the exported files. The API answers with a 404 and this message."""


@dataclass(frozen=True, kw_only=True)
class Store:
    """The exported files in `data_dir`. Times in them are UTC, `Datetime("ms")` without a zone."""

    data_dir: Path

    def days(self) -> list[date]:
        """Every finished day, newest first."""
        found = (path.parent.name.removeprefix("day=") for path in self.data_dir.glob("day=*/manifest.json"))
        return sorted((date.fromisoformat(day) for day in found), reverse=True)

    def manifest(self, day: date) -> Manifest:
        """The day's manifest. Raises NotExported when the day isn't finished."""
        path = self.data_dir / f"day={day}" / "manifest.json"
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            raise NotExported(f"{day} isn't exported") from None

    def scan(self, day: date, name: DayFile) -> pl.LazyFrame:
        """One of a day's files. Filter on `rt` first where you can: `pings` and `labels` are sorted by it."""
        self.manifest(day)
        return pl.scan_parquet(self.data_dir / f"day={day}" / f"{name}.parquet")

    def scan_days(self, name: DayFile, days: list[date] | None = None) -> pl.LazyFrame:
        """The same file of several days, or of every finished one, with each row's service day as `day`."""
        chosen = self.days() if days is None else days
        if not chosen:
            raise NotExported("no day is exported")
        return pl.concat([self.scan(day, name).with_columns(pl.lit(day).alias("day")) for day in chosen])

    def shared(self, name: SharedFile) -> pl.LazyFrame:
        """A file that isn't per day: every stored pattern version, or their points."""
        path = self.data_dir / f"{name}.parquet"
        if not path.exists():
            raise NotExported("no day is exported, so there are no patterns")
        return pl.scan_parquet(path)


def get_store(request: Request) -> Store:
    """The app's store."""
    return request.app.state.store


StoreDep = Annotated[Store, Depends(get_store)]
