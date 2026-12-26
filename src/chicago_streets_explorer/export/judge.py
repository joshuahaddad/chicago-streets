"""A day's pings judged in parallel: each worker process takes a file of whole vehicles and writes two back."""

import itertools
import multiprocessing
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from chicago_streets.labels.labeller import PatternKey, Stop
from chicago_streets.labels.replay import Committed, Version
from chicago_streets_explorer.verdicts import judge_run

type Versions = Mapping[int, Sequence[Version]]
type Patterns = Mapping[PatternKey, Sequence[Stop]]

TIME = pl.Datetime("us")
EVENT_SCHEMA = {
    "vid": pl.String,
    "stst": pl.Int32,
    "stpid": pl.String,
    "visit": pl.Int16,
    "seq": pl.Int32,
    "pid": pl.Int32,
    "version": TIME,
    "arrived_at": TIME,
    "departed_at": TIME,
    "bracket_s": pl.Float64,
}
RUN_SCHEMA = {"vid": pl.String, "stst": pl.Int32, "stops_expected": pl.Int32}
VERDICT_SCHEMA = {"version": TIME, "verdict": pl.String, "speed_mph": pl.Float64}


@dataclass(frozen=True, kw_only=True)
class Judged:
    """Pings with `version`, `verdict` and `speed_mph`, the departures they give, and each run's expected stops."""

    pings: pl.DataFrame
    events: pl.DataFrame
    runs: pl.DataFrame


def judge(pings: pl.DataFrame, versions: Versions, patterns: Patterns) -> Judged:
    """Every run in `pings` judged. The result's pings are sorted by run and time."""
    pings = pings.sort("vid", "stst", "tmstmp")
    columns = ("vid", "stst", "tmstmp", "inserted_at", "pid", "pdist", "lat", "lon")
    found: list[tuple[object, ...]] = []
    events: list[tuple[object, ...]] = []
    runs: list[tuple[object, ...]] = []
    for (vid, stst), group in itertools.groupby(pings.select(columns).iter_rows(), key=lambda row: (row[0], row[1])):
        positions = [
            Committed(tmstmp=tmstmp, known_at=known_at, pid=pid, pdist=pdist, lat=lat, lon=lon)
            for _, _, tmstmp, known_at, pid, pdist, lat, lon in group
        ]
        run = judge_run(positions, versions, patterns)
        found += zip(run.versions, run.verdicts, run.speeds, strict=True)
        runs.append((vid, stst, run.stops_expected))
        events += [
            (vid, stst, e.stpid, e.visit, e.seq, e.pid, e.version, e.arrived_at, e.departed_at, e.bracket_s)
            for e in run.events
        ]
    return Judged(
        pings=pings.hstack(pl.DataFrame(found, schema=VERDICT_SCHEMA, orient="row")),
        events=pl.DataFrame(events, schema=EVENT_SCHEMA, orient="row"),
        runs=pl.DataFrame(runs, schema=RUN_SCHEMA, orient="row"),
    )


def judge_files(source: Path, versions: Versions, patterns: Patterns) -> None:
    """`judge` on the pings in folder `source`, its results written beside them."""
    judged = judge(pl.read_ipc(source / "in.arrow"), versions, patterns)
    judged.pings.write_ipc(source / "pings.arrow")
    judged.events.write_ipc(source / "events.arrow")
    judged.runs.write_ipc(source / "runs.arrow")


def judge_day(pings: pl.DataFrame, versions: Versions, patterns: Patterns, *, folder: Path, workers: int) -> Judged:
    """`judge` over a day's pings in `workers` processes, four files of vehicles to each."""
    parts = max(1, workers * 4)
    folders: list[Path] = []
    for i, part in enumerate(pings.with_columns(part=pl.col("vid").hash(0) % parts).partition_by("part")):
        folders.append(folder / f"judge-{i}")
        folders[-1].mkdir()
        part.drop("part").write_ipc(folders[-1] / "in.arrow")
    # Polars has threads, and a forked child would inherit their locks.
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(workers, mp_context=context) as pool:
        for done in [pool.submit(judge_files, f, versions, patterns) for f in folders]:
            done.result()
    return Judged(
        pings=pl.concat([pl.read_ipc(f / "pings.arrow") for f in folders]),
        events=pl.concat([pl.read_ipc(f / "events.arrow") for f in folders]),
        runs=pl.concat([pl.read_ipc(f / "runs.arrow") for f in folders]),
    )
