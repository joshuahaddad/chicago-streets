"""Patterns as lines: a distance along the pattern for every point, and the place a distance is at."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import polars as pl
from numpy.typing import NDArray

from chicago_streets.labels.labeller import FEET_PER_DEGREE, PatternKey

type Floats = NDArray[np.float64]


@dataclass(frozen=True, kw_only=True)
class Line:
    """A pattern version's points in order, each with its distance along the pattern in feet."""

    pdist: Floats
    lat: Floats
    lon: Floats


def feet_between(lat: Floats, lon: Floats, to_lat: Floats, to_lon: Floats) -> Floats:
    """The distance in feet from each point to its other one, flat, as `labeller.feet_apart` measures it."""
    north = (to_lat - lat) * FEET_PER_DEGREE
    east = (to_lon - lon) * FEET_PER_DEGREE * np.cos(np.radians(lat))
    return np.hypot(north, east)


def fill_pdist(pdist: Floats, lat: Floats, lon: Floats, *, length: float | None) -> Floats:
    """`pdist` with its missing values (NaN) filled by distance along the line.

    Between two stops the line's length is scaled to theirs. A waypoint before the first stop is scaled between 0,
    where every pattern starts, and that stop. One after the last stop is scaled up to the pattern's `length`.
    """
    along = np.concatenate([[0.0], np.cumsum(feet_between(lat[:-1], lon[:-1], lat[1:], lon[1:]))])
    known = pdist.copy()
    if np.isnan(known[0]):
        known[0] = 0.0
    if np.isnan(known[-1]):
        stops = np.flatnonzero(~np.isnan(known))
        beyond = known[stops[-1]] + along[-1] - along[stops[-1]]
        known[-1] = beyond if length is None else max(length, known[stops[-1]])
    has = ~np.isnan(known)
    return np.where(has, known, np.interp(along, along[has], known[has]))


def fill_points(points: pl.DataFrame) -> pl.DataFrame:
    """Every version's `points` in `seq` order with `pdist` filled in. They need the version's `ln`."""
    filled: list[pl.DataFrame] = []
    for group in points.sort("pid", "version", "seq").partition_by("pid", "version", maintain_order=True):
        pdist = fill_pdist(
            group["pdist"].cast(pl.Float64).fill_null(float("nan")).to_numpy(),
            group["lat"].to_numpy(),
            group["lon"].to_numpy(),
            length=group["ln"][0],
        )
        filled.append(group.with_columns(pl.Series("pdist", pdist)))
    return pl.concat(filled)


def lines(points: pl.DataFrame) -> dict[PatternKey, Line]:
    """Each version's line, from `fill_points`' rows."""
    result: dict[PatternKey, Line] = {}
    for group in points.partition_by("pid", "version", maintain_order=True):
        key: tuple[int, datetime] = (group["pid"][0], group["version"][0])
        result[key] = Line(pdist=group["pdist"].to_numpy(), lat=group["lat"].to_numpy(), lon=group["lon"].to_numpy())
    return result


def place_errors(pings: pl.DataFrame, by_version: Mapping[PatternKey, Line]) -> pl.Series:
    """The feet from each ping to the place its `pdist` is at on its version's line, null without a version."""
    errors = np.full(pings.height, np.nan)
    rows = pings.select("pid", "version", "pdist", "lat", "lon").with_row_index("row").drop_nulls("version")
    for group in rows.partition_by("pid", "version"):
        line = by_version.get((group["pid"][0], group["version"][0]))
        if line is None:
            continue
        pdist = group["pdist"].cast(pl.Float64).to_numpy()
        errors[group["row"].to_numpy()] = feet_between(
            group["lat"].to_numpy(),
            group["lon"].to_numpy(),
            np.interp(pdist, line.pdist, line.lat),
            np.interp(pdist, line.pdist, line.lon),
        )
    return pl.Series("place_error_ft", errors).fill_nan(None)
