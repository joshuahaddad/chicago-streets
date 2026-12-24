"""How fast a route's buses moved on its last whole service day: feet a second. A batch feature.

`route_speed_day` makes a service day's rows for the `route_speed` table, which its Dagster asset
(`orchestration.definitions`) stores each morning. `route_speed` is the feature, from that table.
"""

from datetime import date, datetime, timedelta

import polars as pl

from chicago_streets.contracts import contract
from chicago_streets.datasets.pings import TERMINAL_FT
from chicago_streets.ingest.gtfs.schedule import stop_time_utc

# When a day's rows can first be used, from the day's start: 07:30 Chicago time the next morning, when its asset
# runs. That holds for a day's first build. One built again is known when it was built (`datasets.route_speed`).
KNOWN_AFTER = timedelta(hours=31, minutes=30)
# Two days, so one failed morning is tolerated (note 0007).
MAX_AGE = timedelta(days=2)
RUN = ("vid", "stst", "pid", "rt")


def route_speed_span(stsd: date) -> tuple[datetime, datetime]:
    """When the pings service day `stsd` is built from were committed: its start, and when its rows are known."""
    return stop_time_utc(stsd, 0), stop_time_utc(stsd, int(KNOWN_AFTER.total_seconds()))


@contract(
    key=("stsd", "rt"),
    columns={"stsd": pl.Date, "rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")},
    reach=KNOWN_AFTER,
)
def route_speed_day(pings: pl.LazyFrame, stsd: date) -> pl.LazyFrame:
    """One row a route on service day `stsd`, from the pings committed in `route_speed_span(stsd)`.

    The speed is all its runs' feet over all their seconds, each from its first ping past the terminal to its last.
    """
    _, known_at = route_speed_span(stsd)
    runs = (
        pings.filter(pl.col("stsd") == stsd, pl.col("known_at") <= known_at, pl.col("pdist") > TERMINAL_FT)
        .sort("tmstmp")
        .group_by(RUN)
        .agg(
            feet=(pl.col("pdist").last() - pl.col("pdist").first()).clip(0),
            seconds=(pl.col("tmstmp").last() - pl.col("tmstmp").first()).dt.total_seconds(),
        )
    )
    return (
        runs.group_by("rt")
        .agg(pl.col("feet", "seconds").sum())
        .filter(pl.col("seconds") > 0)
        .select(
            pl.lit(stsd).alias("stsd"),
            "rt",
            route_fps=pl.col("feet") / pl.col("seconds"),
            known_at=pl.lit(known_at, pl.Datetime("us")),
        )
    )


@contract(
    key=("rt",),
    columns={"rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")},
    max_age=MAX_AGE,
    reach=MAX_AGE,  # Far enough to see the newer day that a rebuilt one is behind.
)
def route_speed(route_speed_table: pl.LazyFrame) -> pl.LazyFrame:
    """One row a route and build: the route's speed on the newest service day known by then.

    A build of a day behind the newest gives no row, so rebuilding an old day changes no later ask. Nor does a build
    of a day already about `MAX_AGE` past its first `known_at`: it would make a value too old to use look new.
    """
    since_day = pl.col("known_at") - pl.col("stsd").cast(pl.Datetime("us"))
    in_order = route_speed_table.filter(since_day <= KNOWN_AFTER + MAX_AGE).sort("known_at", "stsd")
    newest = in_order.filter(pl.col("stsd") == pl.col("stsd").cum_max().over("rt"))
    return newest.select("rt", "route_fps", "known_at")
