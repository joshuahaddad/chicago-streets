"""Builds the lab's toy regression set: how long a bus takes from one stop to a later one of its run.

    uv run --frozen python blood/lab/compare/legs.py EXPLORER_DATA OUT.arrow

A row is a leg of 3 to 12 stops. Its inputs were all known when the leg's first departure became known;
its day is the service day, so a split by `day` never shares one.
"""

import sys
from pathlib import Path

import polars as pl

DAYS = [f"2026-12-{day:02d}" for day in (5, 6, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 19, 20, 21)]
LOOKBACK = 5
ROWS_A_DAY = 40_000
RUN = ["vid", "stst", "pid", "version"]


def pace(seconds: pl.Expr, feet: pl.Expr) -> pl.Expr:
    """Seconds per thousand feet, held to what a bus in traffic can do."""
    return (seconds / (feet / 1000)).clip(20, 600)


def legs(data: Path, day: str, stops: pl.DataFrame) -> pl.DataFrame:
    labels = (
        pl.read_parquet(data / f"day={day}" / "labels.parquet")
        .filter(~pl.col("withdrawn"))
        .join(stops, on=["pid", "version", "seq"])
        .sort(*RUN, "seq")
        .with_columns(pl.int_range(pl.len()).over(RUN).alias("at"))
        .with_columns(
            known_ms=pl.max_horizontal("known_at", pl.col("known_at").shift(LOOKBACK).over(RUN)),
            back_ft=pl.col("pdist") - pl.col("pdist").shift(LOOKBACK).over(RUN),
            back_s=(pl.col("arrived_at") - pl.col("departed_at").shift(LOOKBACK).over(RUN)).dt.total_milliseconds()
            / 1000,
        )
    )
    past = labels.filter((pl.col("back_ft") > 500) & (pl.col("back_s") > 0)).sort("rt", "known_ms")
    route = past.rolling("known_ms", period="30m", closed="both", group_by="rt").agg(
        route_ft=pl.col("back_ft").sum(), route_s=pl.col("back_s").sum()
    )
    starts = past.sample(min(past.height, ROWS_A_DAY * 2), seed=1, shuffle=True).with_columns(
        to=pl.col("at") + 3 + pl.int_range(pl.len()) % 10
    )
    ends = labels.select(
        *RUN, to="at", end_ft="pdist", end_at="arrived_at", end_seq="seq", end_scheduled="scheduled_at"
    )
    chicago = pl.col("known_ms").dt.replace_time_zone("UTC").dt.convert_time_zone("America/Chicago")
    turn = (chicago.dt.hour() + chicago.dt.minute() / 60) * (2 * 3.141592653589793 / 24)
    return (
        starts.join(ends, on=[*RUN, "to"])
        .sort("known_ms")
        .join_asof(route.sort("known_ms"), on="known_ms", by="rt", allow_exact_matches=False, check_sortedness=False)
        .with_columns(
            feet=pl.col("end_ft") - pl.col("pdist"),
            seconds=(pl.col("end_at") - pl.col("departed_at")).dt.total_milliseconds() / 1000,
            scheduled=(pl.col("end_scheduled") - pl.col("scheduled_at")).dt.total_milliseconds() / 1000,
            bus_pace=pace(pl.col("back_s"), pl.col("back_ft")),
            route_pace=pace(pl.col("route_s"), pl.col("route_ft")),
            turn=turn,
            weekend=(chicago.dt.weekday() >= 6).cast(pl.Float64),
        )
        .filter((pl.col("feet") > 500) & pl.col("seconds").is_between(1, 3600) & pl.col("route_pace").is_not_null())
        .sample(fraction=1.0, seed=2, shuffle=True)
        .head(ROWS_A_DAY)
        .select(
            day=pl.lit(int(day[-2:]), pl.Float64),
            seconds="seconds",
            scheduled=pl.col("scheduled").fill_null(float("nan")),
            kft=pl.col("feet") / 1000,
            bus_pace="bus_pace",
            route_pace="route_pace",
            kft_bus=pl.col("feet") / 1000 * pl.col("bus_pace"),
            kft_route=pl.col("feet") / 1000 * pl.col("route_pace"),
            hour_sin=pl.col("turn").sin(),
            hour_cos=pl.col("turn").cos(),
            weekend="weekend",
        )
    )


def main() -> None:
    data, out = Path(sys.argv[1]), Path(sys.argv[2])
    stops = (
        pl.read_parquet(data / "pattern_points.parquet")
        .filter(pl.col("stpid").is_not_null())
        .select("pid", "version", "seq", "pdist")
    )
    frame = pl.concat([legs(data, day, stops) for day in DAYS]).rechunk()
    print(frame.describe())
    print(frame.group_by("day").len().sort("day"))
    frame.write_ipc(
        out, compression="uncompressed", compat_level=pl.CompatLevel.oldest(), record_batch_size=frame.height
    )


if __name__ == "__main__":
    main()
