"""How far from the stop the bus is when it sends a ping"""

from datetime import timedelta

import polars as pl

from chicago_streets.contracts import Need, contract, pick
from chicago_streets.datasets.patterns import SCHEMA as PATTERNS_SCHEMA
from chicago_streets.datasets.pings import MAX_LAG, RUN, SCHEMA as PINGS_SCHEMA

WINDOW = timedelta(minutes=10)

@contract(
    key=(*RUN, "stpid", "seq"),
    columns={**pick(PINGS_SCHEMA, *RUN, "known_at"), "stpid": pl.String, "seq": pl.Int32, "distance_ft": pl.Float64},
    max_age=WINDOW,
    reach=WINDOW + MAX_LAG,
    needs={
        "pings": Need(columns=pick(PINGS_SCHEMA, *RUN, "pdist", "known_at")),
        "patterns": Need(columns=pick(PATTERNS_SCHEMA, "pid", "stpid", "seq", "pdist", "known_at"))
        },
)
def distance(pings: pl.LazyFrame, patterns: pl.LazyFrame) -> pl.LazyFrame:
    """
    """
    stops = patterns.rename({"known_at": "version"})
    pattern_versions = stops.select("pid", "version").unique()
    ping_on_version = pings.sort("known_at").join_asof(
        pattern_versions.sort("version"),
        left_on="known_at",
        right_on="version",
        by="pid",
    )
    ping_with_stops = ping_on_version.join(
        stops, left_on=["pid", "version"], right_on=["pid", "known_at"]
    )
    with_stops = ping_with_stops.join(stops, on=["pid", "version"])
    return 
