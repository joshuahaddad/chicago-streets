"""How fast a route's buses moved on its last whole service day."""

from datetime import date, timedelta

import polars as pl

from chicago_streets.contracts import Need, contract
from chicago_streets.datasets.pings import RUN, TERMINAL_FT
from chicago_streets.features.batch.table import REACH, span, stored


@contract(
    key=("stsd", "rt"),
    columns={"stsd": pl.Date, "rt": pl.String, "route_fps": pl.Float64, "known_at": pl.Datetime("us")},
    reach=REACH,
    needs={
        "pings": Need(
            columns={
                "vid": pl.String,
                "rt": pl.String,
                "stsd": pl.Date,
                "stst": pl.Int32,
                "pid": pl.Int32,
                "pdist": pl.Int32,
                "tmstmp": pl.Datetime("us"),
                "known_at": pl.Datetime("us"),
            }
        )
    },
)
def route_speed_day(pings: pl.LazyFrame, stsd: date) -> pl.LazyFrame:
    """Each route's speed on a service day, in feet a second, not counting time at the terminal."""
    _, known_at = span(stsd)
    runs = (
        pings.filter(pl.col("stsd") == stsd, pl.col("known_at") <= known_at, pl.col("pdist") > TERMINAL_FT)
        .sort("tmstmp")
        .group_by(*RUN, "rt")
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


# Two days, so one failed morning is tolerated.
route_speed = stored("route_speed", route_speed_day, max_age=timedelta(days=2))
