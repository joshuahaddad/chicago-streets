"""One service day's export: read once from Postgres, judged, joined to labels and schedule, checked and written."""

import json
import os
import resource
import shutil
import tempfile
import time
from datetime import date
from pathlib import Path

import polars as pl
import psycopg

from chicago_streets.database.connection import connect
from chicago_streets.datasets import labels as label_dataset
from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.labels.departure_seen import read_versions
from chicago_streets.labels.labeller import WINDOW, read_patterns
from chicago_streets_explorer.database import read_only_url
from chicago_streets_explorer.export.checks import departures_match, equal_counts, one_verdict_a_ping
from chicago_streets_explorer.export.judge import judge_day
from chicago_streets_explorer.lines import fill_points, lines, place_errors
from chicago_streets_explorer.manifest import Check, Manifest
from chicago_streets_explorer.schedule import add_evidence, add_schedule, missing_trips, pick_run_trips, read_schedule
from chicago_streets_explorer.verdicts import KEPT, VERDICTS

DAYS = "SELECT DISTINCT stsd FROM run_trip ORDER BY stsd"
PINGS = """
    SELECT vid, stst, rt, pid, tmstmp, inserted_at, lat, lon, hdg, pdist, dly, des, tablockid FROM positions
    WHERE tmstmp >= $1 AND tmstmp < $2 AND stsd = $3 AND stst IS NOT NULL
"""
# A wider span than the labeller's, to count the day's pings it never reads.
COUNT = """
    SELECT count(*) FILTER (WHERE stst IS NOT NULL AND tmstmp >= %(start)s AND tmstmp < %(end)s),
           count(*) FILTER (WHERE stst IS NOT NULL AND (tmstmp < %(start)s OR tmstmp >= %(end)s)),
           count(*) FILTER (WHERE stst IS NULL)
    FROM positions
    WHERE stsd = %(day)s AND tmstmp >= %(start)s - interval '1 day' AND tmstmp < %(end)s + interval '1 day'
"""
SEEN = """
    SELECT vid, stst, stpid, visit, seq, pid, version_first_seen AS version, arrived_at, departed_at, bracket_s,
           pattern_gap_s, pattern_backfilled, known_at
    FROM departure_seen WHERE stsd = $1
"""
PATTERN_VERSIONS = "SELECT pid, first_seen AS version, last_seen, rtdir, dtrid, ln FROM pattern_version"
PATTERN_POINTS = "SELECT pid, first_seen AS version, seq, typ, stpid, stpnm, lat, lon, pdist FROM pattern_point"

PING_COLUMNS = (
    "vid", "stst", "rt", "pid", "version", "tmstmp", "inserted_at", "lat", "lon", "hdg", "pdist", "dly", "des",
    "tablockid", "verdict", "speed_mph", "gap_s", "place_error_ft",
)  # fmt: skip
LABEL_COLUMNS = (
    "rt", "vid", "stst", "stpid", "visit", "seq", "pid", "version", "arrived_at", "departed_at", "bracket_s",
    "pattern_gap_s", "pattern_backfilled", "known_at", "withdrawn", "scheduled_at", "delay_s",
)  # fmt: skip
RUN = ["vid", "stst"]
# Small enough that a filter on route reads a few groups of a day's 2 million pings.
ROW_GROUP = 30_000


def newest_labels(seen: pl.DataFrame) -> pl.DataFrame:
    """Each visit's newest row, with `withdrawn`. A withdrawn one keeps its own `known_at` and otherwise has the
    values of the visit's last row that had a departure."""
    visit = ["vid", "stst", "stpid", "visit"]
    seen = seen.sort(*visit, "known_at")
    newest = seen.group_by(visit).agg(
        pl.col("known_at").last(), pl.col("departed_at").last().is_null().alias("withdrawn")
    )
    values = seen.drop("known_at").drop_nulls("departed_at").unique(visit, keep="last", maintain_order=True)
    return newest.join(values, on=visit, how="left")


def summarise_runs(
    pings: pl.DataFrame, labels: pl.DataFrame, expected: pl.DataFrame, trips: pl.DataFrame
) -> pl.DataFrame:
    """One row a run: its pings by verdict, its labels, and its trip. `max_place_error_ft` is over its kept pings."""
    of_pings = pings.sort("tmstmp").group_by(RUN).agg(
        pl.col("rt").mode(maintain_order=True).first(),
        pl.col("rt").unique(maintain_order=True).alias("rts"),
        pl.col("pid").unique(maintain_order=True).alias("pids"),
        pl.col("des").last(),
        pl.col("tablockid").last(),
        pl.col("tmstmp").min().alias("first_ping"),
        pl.col("tmstmp").max().alias("last_ping"),
        pl.len().cast(pl.Int32).alias("pings"),
        *[(pl.col("verdict") == v).sum().cast(pl.Int32).alias(v) for v in VERDICTS if v != KEPT],
        pl.col("gap_s").max().alias("max_gap_s"),
        pl.col("place_error_ft").filter(pl.col("verdict") == KEPT).max().alias("max_place_error_ft"),
    )  # fmt: skip
    current = ~pl.col("withdrawn")
    of_labels = labels.group_by(RUN).agg(
        current.sum().cast(pl.Int32).alias("stops_labelled"),
        pl.col("withdrawn").sum().cast(pl.Int32),
        pl.col("bracket_s").filter(current).max().alias("max_bracket_s"),
        pl.col("delay_s").filter(current).median().alias("median_delay_s"),
    )
    runs = (
        of_pings.join(of_labels, on=RUN, how="left").join(expected, on=RUN, how="left").join(trips, on=RUN, how="left")
    )
    return runs.with_columns(pl.col("stops_labelled", "withdrawn").fill_null(0)).select(
        "rt", *RUN, "rts", "pids", "des", "tablockid", "trip_id", "feed_id", "first_ping", "last_ping", "pings",
        *[v for v in VERDICTS if v != KEPT], "stops_expected", "stops_labelled", "withdrawn", "max_bracket_s",
        "max_gap_s", "max_place_error_ft", "median_delay_s",
    ).sort("rt", *RUN)  # fmt: skip


def write_parquet(frame: pl.DataFrame, path: Path) -> None:
    """`frame` as Parquet, its times cut to milliseconds, written beside `path` and renamed into place."""
    times = [name for name, dtype in frame.schema.items() if isinstance(dtype, pl.Datetime)]
    partial = path.with_name(f".{path.name}.{os.getpid()}")
    frame.with_columns(pl.col(times).cast(pl.Datetime("ms"))).write_parquet(partial, row_group_size=ROW_GROUP)
    partial.replace(path)


def read_points(url: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Every pattern version, and every version's points with `pdist` filled in."""
    versions = pl.read_database_uri(PATTERN_VERSIONS, url, engine="adbc").sort("pid", "version")
    points = pl.read_database_uri(PATTERN_POINTS, url, engine="adbc")
    return versions, fill_points(points.join(versions.select("pid", "version", "ln"), on=["pid", "version"])).drop("ln")


def finished_days(database_url: str, *, timeout_s: int) -> list[date]:
    """The service days that have labels and trips."""
    with connect(read_only_url(database_url, timeout_s=timeout_s)) as conn:
        return [row[0] for row in conn.execute(DAYS).fetchall()]


def export_day(database_url: str, day: date, *, data_dir: Path, workers: int, timeout_s: int) -> Manifest:
    """Export `day` to `data_dir`, replacing an earlier export of it, and return its manifest."""
    began = time.monotonic()
    data_dir.mkdir(parents=True, exist_ok=True)
    url = read_only_url(database_url, timeout_s=timeout_s)
    folder = Path(tempfile.mkdtemp(prefix=f".day={day}-", dir=data_dir))
    try:
        with connect(url) as conn:
            manifest = build_day(conn, url, day, folder=folder, data_dir=data_dir, workers=workers)
        manifest["seconds"] = round(time.monotonic() - began, 1)
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        folder.chmod(0o755)
        final = data_dir / f"day={day}"
        if final.exists():
            old = Path(tempfile.mkdtemp(prefix=f".old={day}-", dir=data_dir))
            final.rename(old / final.name)
            folder.rename(final)
            shutil.rmtree(old)
        else:
            folder.rename(final)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return manifest


def build_day(conn: psycopg.Connection, url: str, day: date, *, folder: Path, data_dir: Path, workers: int) -> Manifest:
    """Write the day's Parquet files into `folder` and the shared pattern files into `data_dir`."""
    start = stop_time_utc(day, 0)
    window = {"start": start, "end": start + WINDOW, "day": day}
    raw = pl.read_database_uri(
        PINGS, url, engine="adbc", execute_options={"parameters": (window["start"], window["end"], day)}
    )
    counted = conn.execute(COUNT, window).fetchone() or (0, 0, 0)
    pattern_versions, points = read_points(url)
    judged = judge_day(raw, read_versions(conn), read_patterns(conn), folder=folder, workers=workers)
    del raw
    pings = judged.pings.with_columns(
        (pl.col("tmstmp").diff().over(RUN).dt.total_milliseconds() / 1000).alias("gap_s"),
        place_errors(judged.pings, lines(points)),
    ).select(PING_COLUMNS)

    seen = pl.read_database_uri(SEEN, url, engine="adbc", execute_options={"parameters": (day,)})
    schedule = read_schedule(conn, url, day)
    run_pids = pings.group_by("rt", *RUN, "pid").agg(pl.len().alias("pings"))
    trips = pick_run_trips(run_pids, schedule.run_trips).unique([*RUN, "pid"], keep="first", maintain_order=True)
    labels = add_schedule(newest_labels(seen), trips, schedule.stop_times, day)
    labels = labels.join(trips.select(*RUN, "pid", "rt"), on=[*RUN, "pid"], how="left")
    labels = labels.select(LABEL_COLUMNS).sort("rt", *RUN, "departed_at", "seq")
    run_trips = trips.drop_nulls("trip_id").unique(RUN, keep="first", maintain_order=True)
    run_trips = run_trips.select(*RUN, "trip_id", pl.lit(schedule.feed_id).alias("feed_id"))
    runs = summarise_runs(pings, labels, judged.runs, run_trips)
    tripless = runs.filter(pl.col("trip_id").is_null())
    missing = add_evidence(missing_trips(conn, schedule, day), pings, tripless)

    current = labels.filter(~pl.col("withdrawn"))
    checks = [
        equal_counts("ping_count", database=counted[0], exported=pings.height),
        one_verdict_a_ping(pings),
        departures_match(judged.events, current),
        equal_counts("label_count", datasets_labels=label_dataset.load(url, day).height, exported=current.height),
        equal_counts(
            "one_row_a_run_and_a_label",
            rows=runs.height + labels.height,
            distinct=pings.select(RUN).n_unique() + seen.select(*RUN, "stpid", "visit").n_unique(),
        ),
        Check(name="newest_feed", ok=schedule.newest, counts={}, examples=[]),
    ]
    write_parquet(pings.sort("rt", *RUN, "tmstmp"), folder / "pings.parquet")
    write_parquet(labels, folder / "labels.parquet")
    write_parquet(runs, folder / "runs.parquet")
    write_parquet(missing, folder / "missing_trips.parquet")
    write_parquet(pattern_versions, data_dir / "pattern_versions.parquet")
    write_parquet(points, data_dir / "pattern_points.parquet")
    for part in folder.glob("judge-*"):
        shutil.rmtree(part)
    verdicts = dict(pings.group_by("verdict").len().sort("verdict").iter_rows())
    return {
        "day": day.isoformat(),
        "exported_at": time.time_ns() // 1_000_000,
        "rows": {"pings": pings.height, "labels": current.height, "runs": runs.height, "missing_trips": missing.height},
        "routes": pings["rt"].n_unique(),
        "withdrawn": labels.height - current.height,
        "verdicts": {v: verdicts.get(v, 0) for v in VERDICTS},
        "runs_without_a_trip": runs["trip_id"].null_count(),
        "runs_on_two_routes": runs.filter(pl.col("rts").list.len() > 1).height,
        "labels_without_a_schedule": current["scheduled_at"].null_count(),
        "pings_outside_the_window": counted[1],
        "pings_without_a_run": counted[2],
        "feed_id": schedule.feed_id,
        "seconds": 0,
        "checks_ok": all(check["ok"] for check in checks),
        "checks": checks,
        "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
    }
