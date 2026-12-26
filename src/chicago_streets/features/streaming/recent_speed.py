"""How fast a bus has been moving: feet a second over its last 10 minutes of pings. A streaming feature.

Each ping gives a row, known when the ping was committed, so a bus's newest row is its speed now.
"""

from datetime import timedelta

import polars as pl

from chicago_streets.contracts import Need, contract
from chicago_streets.datasets.pings import MAX_LAG, RUN, TERMINAL_FT

WINDOW = timedelta(minutes=10)


@contract(
    key=("vid",),
    columns={"vid": pl.String, "recent_fps": pl.Float64, "known_at": pl.Datetime("us")},
    max_age=WINDOW,
    reach=WINDOW + MAX_LAG,
    needs={
        "pings": Need(
            columns={
                "vid": pl.String,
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
def recent_speed(pings: pl.LazyFrame) -> pl.LazyFrame:
    """One row a ping: the speed from the first to the last ping of the run in the 10 minutes up to it.

    Pings at the terminal don't count. The speed is null until there are two, so a bus that starts a run doesn't
    keep the last run's speed.
    """
    in_order = pings.filter(pl.col("known_at") - pl.col("tmstmp") <= MAX_LAG).sort("known_at", "tmstmp")
    # A ping committed after a newer one of its bus is dropped, so a row's window never gains a ping later.
    newest = in_order.filter(pl.col("tmstmp") == pl.col("tmstmp").cum_max().over("vid"))
    driving = pl.col("pdist") > TERMINAL_FT
    feet, times = pl.col("pdist").filter(driving), pl.col("tmstmp").filter(driving)
    return (
        newest.sort("tmstmp")
        .rolling("tmstmp", period=WINDOW, closed="both", group_by=RUN)
        .agg(
            feet=feet.last() - feet.first(),
            seconds=(times.last() - times.first()).dt.total_seconds(),
            known_at=pl.col("known_at").last(),
        )
        .sort("known_at", "tmstmp")
        .unique(["vid", "known_at"], keep="last", maintain_order=True)
        .select(
            "vid",
            # `pdist` can go backward; a bus doesn't.
            recent_fps=pl.when(pl.col("seconds") > 0).then(pl.col("feet").clip(0) / pl.col("seconds")),
            known_at="known_at",
        )
    )
