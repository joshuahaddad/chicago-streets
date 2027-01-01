"""What the Python labeller and replay give, as Arrow files for `cs.labels_parity.main` to compare with.

    uv run --frozen python blood/parity/labels.py export DAY_DIR --pings pings.parquet --points pattern_points.parquet
    uv run --frozen python blood/parity/labels.py made-up MADE_UP_DIR
    uv run --frozen python blood/parity/labels.py time DAY_DIR

`export` reads a recorded day. Its versions have no `last_seen`, so each version's is the next one's `first_seen`, and
its fetch history isn't recorded, so one is made up. `made-up` draws runs that do what the recorded day doesn't: change
pid, change version in the day, leave a gap between versions, and commit minutes late. `time` times the Python code on
what either wrote.
"""

import argparse
import itertools
import math
import multiprocessing
import os
import random
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from chicago_streets.labels import labeller
from chicago_streets.labels.labeller import PatternFetches, Ping, Stop, feet_apart
from chicago_streets.labels.replay import Committed, Version, known_events, replay

FAR = datetime(2100, 1, 1)
RUN = ("vid", "stst")
EVENT = {
    "pid": pl.Int64,
    "version": pl.Datetime("us"),
    "seq": pl.Int64,
    "arrived_at": pl.Datetime("us"),
    "departed_at": pl.Datetime("us"),
    "bracket_s": pl.Float64,
}
LABEL = {"run": pl.Int64, "stpid": pl.String, "visit": pl.Int64, **EVENT}
SEEN = {
    "run": pl.Int64,
    "known_at": pl.Datetime("us"),
    "stpid": pl.String,
    "visit": pl.Int64,
    **EVENT,
    "gap_s": pl.Float64,
    "backfilled": pl.Boolean,
}


def write(df, path):
    """Uncompressed, in one record batch, with only the types `arrow`'s zero-copy views read."""
    df = df.with_columns(pl.col(pl.Datetime, pl.Boolean).to_physical().cast(pl.Int64), pl.col(pl.Int32).cast(pl.Int64))
    df.rechunk().write_ipc(
        path, compression="uncompressed", compat_level=pl.CompatLevel.oldest(), record_batch_size=max(len(df), 1)
    )


def read(path, schema=None):
    return pl.read_ipc(path).cast(schema or {})


TIMES = {c: pl.Datetime("us") for c in ("tmstmp", "known_at")}


class Inputs:
    """What the labels are made from, as the Python code takes it, from the files `save_inputs` wrote."""

    def __init__(self, folder):
        pings = read(folder / "pings.arrow", TIMES)
        self.runs = [
            [
                Committed(known_at=known_at, tmstmp=tmstmp, pid=pid, pdist=pdist, lat=lat, lon=lon)
                for _, _, tmstmp, known_at, pid, pdist, lat, lon in group
            ]
            for _, group in itertools.groupby(pings.iter_rows(), key=lambda row: row[:2])
        ]
        self.patterns = {
            key: tuple(Stop(seq=r[2], stpid=r[3], pdist=r[4], lat=r[5], lon=r[6]) for r in group)
            for key, group in itertools.groupby(
                read(folder / "stops.arrow", {"version": pl.Datetime("us")}).iter_rows(), key=lambda row: row[:2]
            )
        }
        self.versions = {}
        seen = {"first_seen": pl.Datetime("us"), "last_seen": pl.Datetime("us")}
        for pid, first, last in read(folder / "versions.arrow", seen).iter_rows():
            self.versions.setdefault(pid, []).append(Version(first_seen=first, last_seen=last))
        # `PatternFetches` without its database: what `__init__` and `read_bodies` would have read.
        self.fetches = object.__new__(PatternFetches)
        self.fetches.holds, self.fetches.times, self.fetches.keys = {}, {}, {}
        for number, at, pid, held in read(folder / "fetches.arrow", {"at": pl.Datetime("us")}).iter_rows():
            key = ("made-up", number)
            self.fetches.times.setdefault(pid, []).append(at)
            self.fetches.keys.setdefault(pid, []).append(key)
            self.fetches.holds[key] = self.fetches.holds.get(key, frozenset()) | ({pid} if held else set())


def save_inputs(folder, pings, stops, versions, rng):
    """`fetches` are made up: one request every 30 to 90 minutes for every pid, with one pattern in ten missing,
    and a pid's patterns missing until some time in the first six hours."""
    folder.mkdir(parents=True, exist_ok=True)
    write(pings, folder / "pings.arrow")
    write(stops, folder / "stops.arrow")
    write(versions, folder / "versions.arrow")
    at, end = pings["tmstmp"].min() - timedelta(hours=3), pings["tmstmp"].max() + timedelta(hours=3)
    pids = sorted(set(pings["pid"]))
    begins = {pid: at + timedelta(hours=rng.uniform(0, 6)) for pid in pids}
    rows, number = [], 0
    while at < end:
        number += 1
        rows += [(number, at, pid, int(at >= begins[pid] and rng.random() > 0.1)) for pid in pids]
        at += timedelta(microseconds=rng.randint(1_800_000_000, 5_400_000_000))
    write(
        pl.DataFrame(rows, schema=["number", "at", "pid", "held"], orient="row").cast({"at": pl.Datetime("us")}),
        folder / "fetches.arrow",
    )


def recorded_day(folder, pings, points):
    day = pl.read_parquet(pings).select(
        "vid",
        pl.col("stst").cast(pl.Int64),
        pl.col("tmstmp").cast(pl.Datetime("us")),
        pl.col("inserted_at").cast(pl.Datetime("us")).alias("known_at"),
        pl.col("pid").cast(pl.Int64),
        pl.col("pdist").cast(pl.Float64),
        "lat",
        "lon",
    )
    stops = (
        pl.read_parquet(points)
        .filter(pl.col("typ") == "S")
        .select("pid", pl.col("version").cast(pl.Datetime("us")), "seq", "stpid", "pdist", "lat", "lon")
        .sort("pid", "version", "seq")
    )
    versions = (
        stops.select("pid", first_seen="version")
        .unique()
        .sort("pid", "first_seen")
        .with_columns(last_seen=pl.col("first_seen").shift(-1).over("pid").fill_null(FAR))
    )
    save_inputs(folder, day.sort(*RUN, maintain_order=True), stops, versions, random.Random(1))  # noqa: S311 - repeatable, not a secret


def made_up_runs(folder, n=3000):
    rng = random.Random(20261215)  # noqa: S311 - repeatable, not a secret
    day = datetime(2026, 12, 15, 12)
    feet = labeller.FEET_PER_DEGREE
    stops, versions, pings = [], [], []
    for run in range(n):
        # Two pids that share some stops, and a third that shares none, each with one to three versions.
        own = [3 * run + k for k in range(3)]
        for k, pid in enumerate(own):
            first = day - timedelta(days=3)
            for v in range(rng.choice([1, 1, 2, 3])):
                following = day + timedelta(seconds=rng.uniform(1500 * v, 1500 * v + 1500))
                versions.append((pid, first, following - timedelta(seconds=rng.choice([0, 0, 20, 90, 400]))))
                at = rng.choice([0.0, 0.0, 120.5])
                for s in range(rng.randint(1, 25)):
                    name = f"{s + 2 * k}" if k < 2 else f"x{s}"
                    if rng.random() < 0.05:
                        name = "0"  # A stop visited twice.
                    stops.append((pid, first, s + 1, name, at, 41.88, -87.63 + at / feet))
                    at += rng.choice([rng.uniform(200, 2500), 768.0, 1100.0])
                first = following
        pid, pdist, seconds = own[0], rng.choice([0.0, 0.0, 9000.0]), 0
        for _ in range(rng.randint(1, 120)):
            seconds += rng.choice([29, 30, 30, 31, 60, 7, 400 if rng.random() < 0.2 else 30])
            if rng.random() < 0.04:
                pid = rng.choice(own)
            pdist = max(0.0, pdist + rng.choice([0, 0, 40, 500, 768, 900.25, rng.uniform(0, 1500), -300, 6000, -4000]))
            away = rng.choice([0, 0, 0, 0, 1400, 1600, 9000])
            late = rng.uniform(60, 900) if rng.random() < 0.1 else 0
            tmstmp = day + timedelta(seconds=seconds)
            known_at = tmstmp + timedelta(seconds=rng.uniform(1, 40) + late)
            pings.append((f"{run:05}", 43200, tmstmp, known_at, pid, pdist, 41.88, -87.63 + (pdist + away) / feet))
    us = pl.Datetime("us")
    save_inputs(
        folder,
        pl.DataFrame(pings, schema=["vid", "stst", "tmstmp", "known_at", "pid", "pdist", "lat", "lon"], orient="row"),
        pl.DataFrame(stops, schema=["pid", "version", "seq", "stpid", "pdist", "lat", "lon"], orient="row"),
        pl.DataFrame(versions, schema={"pid": pl.Int64, "first_seen": us, "last_seen": us}, orient="row"),
        rng,
    )


def event_values(e):
    return (None,) * 6 if e is None else (e.pid, e.version, e.seq, e.arrived_at, e.departed_at, e.bracket_s)


def seen_rows(run):
    """The rows of `departure_seen` for one run, as `departure_seen.values` makes them."""
    rows = []
    for s in replay(INPUTS.runs[run], INPUTS.versions, INPUTS.patterns):
        e = s.event
        after = (None, None)
        if e is not None:
            after = (
                INPUTS.fetches.pattern_gap_s(e.pid, e.departed_at),
                INPUTS.fetches.backfilled(e.pid, e.departed_at),
            )
        rows.append((run, s.known_at, s.stpid, s.visit, *event_values(e), *after))
    return rows


def save_answers(folder, workers):
    """Every run's labels and replay. Also how often simpler arithmetic would have given another microsecond."""
    labels = [
        (run, e.stpid, e.visit, *event_values(e))
        for run, pings in enumerate(INPUTS.runs)
        for e in known_events(pings, INPUTS.versions, INPUTS.patterns, at=FAR)
    ]
    write(pl.DataFrame(labels, schema=LABEL, orient="row"), folder / "labels.arrow")
    started = time.perf_counter()
    with multiprocessing.get_context("fork").Pool(workers) as pool:
        seen = [row for rows in pool.imap(seen_rows, range(len(INPUTS.runs)), chunksize=16) for row in rows]
    print(f"replay: {len(INPUTS.runs)} runs in {time.perf_counter() - started:.0f} s on {workers} processes")
    write(pl.DataFrame(seen, schema=SEEN, orient="row"), folder / "seen.arrow")
    # Every ping's distance to its pid's first stored stop: the cosine and hypot behind `placed`.
    first = {pid: INPUTS.patterns[(pid, v[0].first_seen)][0] for pid, v in INPUTS.versions.items()}
    feet = [
        feet_apart(
            Ping(tmstmp=p.tmstmp, pid=p.pid, version=FAR, pdist=p.pdist, lat=p.lat, lon=p.lon),
            first[p.pid].lat,
            first[p.pid].lon,
        )
        if p.pid in first
        else None
        for run in INPUTS.runs
        for p in run
    ]
    write(pl.DataFrame({"feet": feet}, schema={"feet": pl.Float64}), folder / "feet.arrow")
    print(f"{len(INPUTS.runs)} runs, {len(feet)} pings, {len(labels)} labels, {len(seen)} seen")
    count_roundings()


def count_roundings():
    counts = dict.fromkeys(("interpolations", "double product, half to even", "half away from zero", "truncated"), 0)
    exact = labeller.interpolate

    def counting(before, after, along):
        us = (after.tmstmp - before.tmstmp) // timedelta(microseconds=1)
        product = (along - before.along) / (after.along - before.along) * us
        answer = (exact(before, after, along) - before.tmstmp) // timedelta(microseconds=1)
        counts["interpolations"] += 1
        counts["double product, half to even"] += round(product) != answer
        counts["half away from zero"] += math.floor(product + 0.5) != answer
        counts["truncated"] += math.floor(product) != answer
        return exact(before, after, along)

    labeller.interpolate = counting
    for pings in INPUTS.runs:
        known_events(pings, INPUTS.versions, INPUTS.patterns, at=FAR)
    labeller.interpolate = exact
    print("microseconds that would differ:", counts)


def time_python(repeats, every):
    """Label every run, and replay one run in `every`, `repeats` times, single-threaded."""
    sample = INPUTS.runs[::every]
    timings = {"label": [], "replay": []}
    for _ in range(repeats):
        started = time.perf_counter()
        for pings in INPUTS.runs:
            known_events(pings, INPUTS.versions, INPUTS.patterns, at=FAR)
        timings["label"].append(time.perf_counter() - started)
        started = time.perf_counter()
        for pings in sample:
            replay(pings, INPUTS.versions, INPUTS.patterns)
        timings["replay"].append(time.perf_counter() - started)
    print(f"load average {os.getloadavg()}; label: {len(INPUTS.runs)} runs; replay: {len(sample)} runs (1 in {every})")
    for name, ts in timings.items():
        print(f"{name}: median {statistics.median(ts):.3f} s, {min(ts):.3f} to {max(ts):.3f}, n={len(ts)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["export", "made-up", "time"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--pings", type=Path)
    parser.add_argument("--points", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--every", type=int, default=50)
    args = parser.parse_args()
    if args.command == "export":
        recorded_day(args.folder, args.pings, args.points)
    elif args.command == "made-up":
        made_up_runs(args.folder)
    INPUTS = Inputs(args.folder)
    if args.command == "time":
        time_python(args.repeats, args.every)
    else:
        save_answers(args.folder, args.workers)
