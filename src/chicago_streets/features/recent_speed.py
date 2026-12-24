"""How fast a bus has been moving: feet a second over its last 10 minutes of pings. A streaming feature.

Each ping gives a row, known when the ping was committed, so a bus's newest row is its speed now.
"""

from datetime import datetime, timedelta

import polars as pl

from chicago_streets.features import pings
from chicago_streets.features.feature import Feature

WINDOW = timedelta(minutes=10)
RUN = ("vid", "stsd", "stst", "pid")


def rows(pings_known: pl.DataFrame) -> pl.DataFrame:
    """One row a ping: `vid`, `recent_fps` and `known_at`.

    The speed is from the first to the last ping of the run in the 10 minutes up to this ping, past the terminal.
    It is null until there are two, so a bus that starts a run doesn't keep the last run's speed.
    """
    in_order = pings_known.filter(pl.col("known_at") - pl.col("tmstmp") <= pings.MAX_LAG).sort("known_at", "tmstmp")
    # A ping committed after a newer one of its bus is dropped, so a row's window never gains a ping later.
    newest = in_order.filter(pl.col("tmstmp") == pl.col("tmstmp").cum_max().over("vid"))
    driving = pl.col("pdist") > pings.TERMINAL_FT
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


def load(database_url: str, start: datetime, end: datetime) -> pl.DataFrame:
    """The rows known from `start` to `end`, worked out from the pings, with a window's more to fill the first."""
    known = rows(pings.load(database_url, start - WINDOW - pings.MAX_LAG, end))
    return known.filter(pl.col("known_at") >= start)


FEATURE = Feature(name="recent_speed", key=("vid",), values=("recent_fps",), max_age=WINDOW, load=load)
