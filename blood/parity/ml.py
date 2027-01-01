"""The oracle for `blood/ml`: real inputs and what the Python code makes of them, as Arrow files Blood can read.

    uv run --frozen python blood/parity/ml.py export OUT [DAY ...]   # inputs and expected outputs
    uv run --frozen python blood/parity/ml.py time OUT DAY RUNS text|numbers  # its times, a JSON line a run

It reads the explorer's Parquet files and no database. Files are uncompressed, one batch each, with strings as
LargeUtf8, which Blood's `arrow` package reads in place.
"""

import json
import sys
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from chicago_streets.contracts import Feature, contract_of
from chicago_streets.datasets.labels import KEY, with_labels
from chicago_streets.evaluation.metrics import evaluate, horizon
from chicago_streets.features.batch.route_speed import route_speed_day
from chicago_streets.features.batch.table import span
from chicago_streets.features.streaming.recent_speed import recent_speed
from chicago_streets.join import as_of

EXPLORER = Path.home() / "unindexed/chicago-streets/explorer"
CTA_DAY = "2026-12-21"
FAST_FPS = pl.Schema({"rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")})
ROUTE_FEATURE = Feature(key=("rt",), columns=FAST_FPS, max_age=timedelta(days=2))


def write(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.rechunk().write_ipc(
        path, compression="uncompressed", compat_level=pl.CompatLevel.oldest(), record_batch_size=max(frame.height, 1)
    )


def pings(day: str) -> pl.DataFrame:
    """A service day's pings, as `datasets.pings` reads them: on a run, in microseconds."""
    return (
        pl.scan_parquet(EXPLORER / f"data/day={day}/pings.parquet", hive_partitioning=False)
        .filter(pl.col("stst").is_not_null())
        .select(
            "vid",
            "rt",
            pl.lit(date.fromisoformat(day)).alias("stsd"),
            "stst",
            "pid",
            "pdist",
            pl.col("tmstmp").cast(pl.Datetime("us")),
            pl.col("inserted_at").cast(pl.Datetime("us")).alias("known_at"),
        )
        .collect()
    )


def late(rows: pl.DataFrame) -> pl.DataFrame:
    """The pings as if many landed late, for the rules about that: the real ones were nearly all committed in order.

    The lag is 0 to 2 minutes in steps of 20 s, so that many are committed together. For a tenth it is up to 20 minutes,
    and for a hundredth 30 hours, past when the day's route speeds are due.
    """
    draw = pl.int_range(pl.len()).hash(seed=7)
    steps = pl.when(draw % 100 == 0).then(5400).when(draw % 10 == 0).then(draw // 1000 % 61).otherwise(draw // 1000 % 7)
    lag = pl.duration(seconds=steps.cast(pl.Int64) * 20)
    return rows.with_columns(known_at=pl.col("tmstmp") + lag)


def predictions() -> pl.DataFrame:
    return (
        pl.scan_parquet(EXPLORER / f"cta-study/predictions-{CTA_DAY}.parquet")
        .select(
            pl.col("made_at").cast(pl.Datetime("us")),
            "vid",
            pl.lit(date.fromisoformat(CTA_DAY)).alias("stsd"),
            "stst",
            "stpid",
            "rt",
            pl.col("predicted_at").cast(pl.Datetime("us")),
        )
        .collect()
    )


def labels() -> pl.DataFrame:
    return pl.read_parquet(EXPLORER / f"cta-study/labels-{CTA_DAY}.parquet")


def speeds(rows: pl.DataFrame) -> pl.DataFrame:
    return recent_speed(rows.lazy()).collect()


def route_speeds(day: str, rows: pl.DataFrame) -> pl.DataFrame:
    return route_speed_day(rows.lazy(), date.fromisoformat(day)).collect()


def bands(labelled: pl.DataFrame) -> pl.DataFrame:
    banded = labelled.with_columns(horizon=horizon("predicted_at")).drop_nulls("horizon")
    return evaluate(banded, target_col="departed_at", pred_col="predicted_at", by=["horizon"])


def export(out: Path, days: list[str]) -> None:
    real = {day: pings(day) for day in days}
    for name, rows in [*real.items(), (f"{CTA_DAY}-late", late(real[CTA_DAY]))]:
        day, fps = name[:10], speeds(rows)
        write(rows, out / name / "pings.arrow")
        write(fps.sort("vid", "known_at"), out / name / "recent_speed.arrow")
        write(route_speeds(day, rows).sort("rt"), out / name / "route_speed.arrow")
        print(name, "pings", rows.height, "speeds", fps.height, flush=True)
    asks, seen = predictions(), labels()
    print("labels twice at one time:", seen.height - seen.n_unique([*KEY, "departed_at"]))
    write(asks, out / "predictions.arrow")
    write(seen, out / "labels.arrow")
    labelled = with_labels(asks, seen)
    write(labelled.select("made_at", *KEY, "departed_at", "arrived_at", "bracket_s", "pattern_gap_s", "visits"),
          out / "labelled.arrow")  # fmt: skip
    write(bands(labelled).with_columns(pl.col("horizon").cast(pl.String), pl.col("n").cast(pl.Int64)),
          out / "bands.arrow")  # fmt: skip
    # The bus's speed at every prediction, and its route's on the day before.
    bus = speeds(pings(CTA_DAY))
    joined = as_of(asks.select("made_at", "vid", "rt"), bus.lazy(), contract_of(recent_speed))  # type: ignore[arg-type]
    before = route_speeds("2026-12-20", pings("2026-12-20")).drop("stsd")
    joined = as_of(joined, before.lazy(), ROUTE_FEATURE)
    write(joined.select("recent_fps", "route_fps"), out / "joined.arrow")
    print(joined.null_count(), span(date.fromisoformat(CTA_DAY)), flush=True)


def clock(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return round(time.perf_counter() - start, 4)


def numbered(*frames: pl.DataFrame) -> list[pl.DataFrame]:
    """The frames with each text id as a small integer, as `blood/ml` keeps its ids: text costs polars more to match."""
    ids = ("vid", "rt", "stpid")
    texts = pl.concat([f.select(pl.col(c).alias("id")) for f in frames for c in ids if c in f.columns]).unique()
    number = dict(zip(texts["id"], range(texts.height), strict=True))
    return [
        f.with_columns(pl.col(c).replace_strict(number, return_dtype=pl.UInt32) for c in ids if c in f.columns)
        for f in frames
    ]


def timed(day: str, runs: int, ids: str) -> None:
    rows, asks, seen = pings(day), predictions(), labels()
    if ids == "numbers":
        rows, asks, seen = numbered(rows, asks, seen)
    bus, labelled, feature = speeds(rows), with_labels(asks, seen), contract_of(recent_speed)
    assert isinstance(feature, Feature)
    keys = asks.select("made_at", "vid")
    for _ in range(runs):
        print(
            json.dumps(
                {
                    "threads": pl.thread_pool_size(),
                    "ids": ids,
                    "recent_speed": clock(lambda: speeds(rows)),
                    "route_speed": clock(lambda: route_speeds(day, rows)),
                    "as_of": clock(lambda: as_of(keys, bus.lazy(), feature)),
                    "with_labels": clock(lambda: with_labels(asks, seen)),
                    "evaluate": clock(lambda: bands(labelled)),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    command, where, *rest = sys.argv[1:]
    if command == "export":
        export(Path(where), rest or ["2026-12-04", "2026-12-15", "2026-12-20", CTA_DAY])
    else:
        timed(rest[0], int(rest[1]), rest[2])
