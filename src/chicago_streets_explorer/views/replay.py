"""Replay: what the buses did on a day, on a map.

Times are seconds of the service day, which pass 86,400 after midnight.
"""

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from fastapi import APIRouter, Response

from chicago_streets_explorer.responses import arrow_response, json_rows
from chicago_streets_explorer.store import Store, StoreDep

router = APIRouter(prefix="/api/replay")

CHICAGO = ZoneInfo("America/Chicago")
# Past this without a ping a bus is quiet: its last place is only where it was. Two missed pings or more.
QUIET_AFTER_S = 120
# A quiet bus is taken off the map after this.
GONE_AFTER_S = 900
# A run's last ping with more than this left of its pattern isn't the end of its trip.
UNFINISHED_FT = 2640
STEP_S = 20
# A kept ping farther than this from where its pdist puts it: the labeller's own limit, which it only checks at a
# trip's start.
FAR_FT = 1500


@dataclass(frozen=True, kw_only=True)
class Day:
    """A day's pings by vehicle and time, and the lines of the pattern versions they are on."""

    pings: pl.DataFrame
    lines: pl.DataFrame


def day_start(day: date) -> datetime:
    """Second 0 of the service day, naive UTC: noon less 12 hours, as GTFS counts it."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=CHICAGO)
    return noon.astimezone(UTC).replace(tzinfo=None) - timedelta(hours=12)


def with_shown(pings: pl.DataFrame) -> pl.DataFrame:
    """Adds `shown_s`: how long after each ping its bus stays on the map, unless a newer ping comes first.

    A bus that is heard from again on the same run, or stops short of its pattern's end, stays for GONE_AFTER_S and is
    quiet from QUIET_AFTER_S on. One that has finished its run leaves at QUIET_AFTER_S. `pings` are by `vid` and `s`.
    """
    last_of_run = pl.col("s") == pl.col("s").max().over("vid", "stst")
    unfinished = (pl.col("ln") - pl.col("pdist") > UNFINISHED_FT).fill_null(False)
    stays = pl.when(~last_of_run | unfinished).then(GONE_AFTER_S).otherwise(QUIET_AFTER_S)
    until_next = pl.col("s").shift(-1).over("vid") - pl.col("s")
    return pings.with_columns(pl.min_horizontal(stays, until_next).cast(pl.Int32).alias("shown_s"))


def with_delay(pings: pl.DataFrame, labels: pl.DataFrame) -> pl.DataFrame:
    """Adds `delay_s`: the label's delay at the last stop the run had left by each ping."""
    left = labels.drop_nulls("delay_s").select("vid", "stst", "delay_s", pl.col("departed_at").alias("tmstmp"))
    return pings.sort("tmstmp").join_asof(left.sort("tmstmp"), on="tmstmp", by=["vid", "stst"], check_sortedness=False)


def prepare(store: Store, day: date) -> Day:
    """Read and join everything the view needs of a day."""
    start = pl.lit(day_start(day), dtype=pl.Datetime("ms"))
    pings = (
        store.scan(day, "pings")
        .select(
            "vid", "stst", "rt", "pid", "version", "tmstmp", "hdg", "pdist", "verdict",
            pl.col("speed_mph").cast(pl.Float32),
            pl.col("place_error_ft").round().cast(pl.Int32),
            (pl.col("lat") * 1e6).round().cast(pl.Int32).alias("lat_e6"),
            (pl.col("lon") * 1e6).round().cast(pl.Int32).alias("lon_e6"),
        )
        .collect()
    )  # fmt: skip
    used = pings.select("pid", "version").drop_nulls().unique().sort("pid", "version").with_row_index("line")
    versions = store.shared("pattern_versions").select("pid", "version", "ln").collect()
    labels = store.scan(day, "labels").filter(~pl.col("withdrawn")).collect()
    joined = (
        with_delay(pings, labels)
        .join(used.join(versions, on=["pid", "version"], how="left"), on=["pid", "version"], how="left")
        .with_columns((pl.col("tmstmp") - start).dt.total_seconds().cast(pl.Int32).alias("s"))
        .sort("vid", "s")
    )
    lines = used.lazy().join(store.shared("pattern_points"), on=["pid", "version"]).sort("line", "seq").collect()
    pings = with_shown(joined).select(
        pl.col("vid", "rt", "verdict").cast(pl.Categorical),
        pl.col("line").cast(pl.Int32),
        pl.col("delay_s").round().cast(pl.Int32),
        "stst", "pid", "s", "lat_e6", "lon_e6", "hdg", "pdist", "speed_mph", "place_error_ft", "shown_s",
    )  # fmt: skip
    return Day(pings=pings, lines=lines)


@lru_cache(maxsize=2)
def cached(store: Store, day: date, _exported_at: int) -> Day:
    """`prepare`, kept for the two days last asked for."""
    return prepare(store, day)


one_at_a_time = threading.Lock()


def open_day(store: Store, day: date) -> Day:
    """The prepared day. The view asks for three things at once, and only the first does the work."""
    with one_at_a_time:
        return cached(store, day, store.manifest(day)["exported_at"])


def chosen(
    rt: str | None = None, pid: int | None = None, vid: str | None = None, stst: int | None = None
) -> list[pl.Expr]:
    """Filters on the ones given. `rt` is route names with commas between."""
    wanted: list[pl.Expr] = []
    if rt is not None:
        wanted.append(pl.col("rt").cast(pl.String).is_in(rt.split(",")))
    if pid is not None:
        wanted.append(pl.col("pid") == pid)
    if vid is not None:
        wanted.append(pl.col("vid").cast(pl.String) == vid)
    if stst is not None:
        wanted.append(pl.col("stst") == stst)
    return wanted


def count_at(pings: pl.DataFrame, seconds: np.ndarray) -> tuple[list[int], list[int]]:
    """How many buses had reported lately, and how many were quiet, at each of `seconds`."""

    def between(begin: np.ndarray, end: np.ndarray) -> list[int]:
        """Intervals `[begin, end)` holding each second."""
        begun = np.searchsorted(np.sort(begin), seconds, side="right")
        return (begun - np.searchsorted(np.sort(end), seconds, side="right")).tolist()

    at, shown = pings["s"].to_numpy(), pings["shown_s"].to_numpy()
    quiet = shown > QUIET_AFTER_S
    heard = between(at, at + np.minimum(shown, QUIET_AFTER_S))
    return heard, between(at[quiet] + QUIET_AFTER_S, at[quiet] + shown[quiet])


@router.get("/timeline/{day}")
def timeline(day: date, store: StoreDep, rt: str | None = None, pid: int | None = None) -> Mapping[str, Any]:
    """The buses reporting and the buses gone quiet every STEP_S of the day, as the map draws them."""
    pings = open_day(store, day).pings
    first = int(pings.select(pl.col("s").min()).item()) // STEP_S * STEP_S
    last = int(pings.select(pl.col("s").max()).item())
    seconds = np.arange(first, last + STEP_S, STEP_S)
    reporting, quiet = count_at(pings.filter(*chosen(rt, pid)), seconds)
    return {"from": first, "to": int(seconds[-1]), "step": STEP_S, "reporting": reporting, "quiet": quiet}


@router.get("/far/{day}")
def far(day: date, store: StoreDep, rt: str | None = None, pid: int | None = None) -> list[dict[str, Any]]:
    """The farthest kept ping of every run that has one over FAR_FT from its place on the line, by time."""
    kept = pl.col("verdict").cast(pl.String) == "kept"
    found = open_day(store, day).pings.lazy().filter(kept, pl.col("place_error_ft") > FAR_FT, *chosen(rt, pid))
    farthest = found.sort("place_error_ft", descending=True).unique(["vid", "stst"], keep="first", maintain_order=True)
    places = (pl.col("lat_e6") / 1e6).alias("lat"), (pl.col("lon_e6") / 1e6).alias("lon")
    return json_rows(
        farthest.sort("s", "vid")
        .select(pl.col("vid", "rt").cast(pl.String), "stst", "s", "place_error_ft", *places)
        .collect()
    )


@router.get("/pings/{day}")
def pings(
    day: date,
    store: StoreDep,
    rt: str | None = None,
    pid: int | None = None,
    vid: str | None = None,
    stst: int | None = None,
    from_s: int | None = None,
    to_s: int | None = None,
) -> Response:
    """Pings by `vid` and time.

    With `from_s` and `to_s` they are the ones needed to draw that stretch: also those before it whose bus is still
    on the map when it starts, and those just after it that a bus moves towards.
    """
    wanted = chosen(rt, pid, vid, stst)
    if from_s is not None:
        wanted.append(pl.col("s") >= from_s - GONE_AFTER_S)
    if to_s is not None:
        wanted.append(pl.col("s") <= to_s + QUIET_AFTER_S)
    found = open_day(store, day).pings.lazy().filter(*wanted).drop("pid").collect()
    return arrow_response(found.with_columns(pl.col(pl.Categorical).cast(pl.String)))


@router.get("/lines/{day}")
def lines(
    day: date,
    store: StoreDep,
    rt: str | None = None,
    pid: int | None = None,
    vid: str | None = None,
    stst: int | None = None,
) -> Response:
    """The points of every pattern version the pings are on, in order. `line` is what a ping's `line` names."""
    of_day = open_day(store, day)
    used = of_day.pings.lazy().filter(*chosen(rt, pid, vid, stst)).select("line").unique()
    found = of_day.lines.lazy().with_columns(pl.col("line").cast(pl.Int32)).join(used, on="line", how="semi")
    stop = pl.when(pl.col("typ") == "S")
    return arrow_response(
        found.sort("line", "seq")
        .select(
            "line", "pid", "version", "lat", "lon", pl.col("pdist").cast(pl.Float32),
            stop.then("stpid").alias("stpid"), stop.then("stpnm").alias("stpnm"),
        )
        .collect()
    )  # fmt: skip
