"""Where a bus was known_at a time

This is essentially pings but decouples the concept of 'newest' (tmstmp) and 'known' (known_at)
"""

from datetime import timedelta

import polars as pl

from chicago_streets.contracts import Need, contract, pick
from chicago_streets.datasets.pings import MAX_LAG, RUN, SCHEMA


@contract(
    key=("vid",),
    columns={**pick(SCHEMA, *RUN, "tmstmp", "known_at"), "bus_pdist": SCHEMA["pdist"]},
    # Past this, a bus has likely gone quiet, and its position says little about where it is.
    max_age=timedelta(minutes=10),
    reach=MAX_LAG,
    needs={"pings": Need(columns=pick(SCHEMA, *RUN, "pdist", "tmstmp", "known_at"))},
)
def last_ping(pings: pl.LazyFrame) -> pl.LazyFrame:
    """One row a ping, but for one that says less than we knew: over `MAX_LAG` late, or older than its bus's newest."""
    ordered = pings.filter(pl.col("known_at") - pl.col("tmstmp") <= MAX_LAG).sort("known_at", "tmstmp")
    newest = ordered.filter(pl.col("tmstmp") == pl.col("tmstmp").cum_max().over("vid"))
    return newest.unique(["vid", "known_at"], keep="last", maintain_order=True).select(
        *RUN, "tmstmp", "known_at", bus_pdist="pdist"
    )
