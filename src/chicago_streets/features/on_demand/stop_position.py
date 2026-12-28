"""Where the asked stop is on the bus's pattern, in the same feet as the bus's position. An on-demand feature."""

import polars as pl

from chicago_streets.contracts import TIME, Columns, Contract, Need, contract, pick
from chicago_streets.datasets.patterns import SCHEMA as PATTERNS
from chicago_streets.datasets.pings import SCHEMA as PINGS


def key(ask: Contract) -> tuple[str, ...]:
    return ask.key


def columns(ask: Contract) -> Columns:
    return {**pick(ask.columns, *ask.key), "stop_pdist": PATTERNS["pdist"]}


def needs(ask: Contract) -> dict[str, Need]:
    joined = {"made_at": TIME, **pick(PATTERNS, "pid", "stpid"), "bus_pdist": PINGS["pdist"]}
    return {
        "joined": Need(key=ask.key, columns=joined),
        "patterns": Need(columns=pick(PATTERNS, "pid", "stpid", "pdist", "known_at")),
    }


@contract(key=key, columns=columns, needs=needs)
def stop_position(joined: pl.LazyFrame, patterns: pl.LazyFrame, ask: Contract) -> pl.LazyFrame:
    """The stop's nearest place at or ahead of the bus, on the pattern's newest version known at `made_at`.

    Null when the bus isn't heading for the stop as far as was known: it has passed it, its pattern doesn't have it,
    or the bus has no recent ping.
    """
    stops = patterns.select("pid", "stpid", version="known_at", stop_pdist="pdist")
    # The version is picked before its stops, so one that a newer version dropped doesn't come back.
    versions = stops.select("pid", "version").unique().sort("version")
    on_version = joined.sort("made_at").join_asof(
        versions, left_on="made_at", right_on="version", by="pid", check_sortedness=False
    )
    return (
        on_version.with_columns(pl.col("bus_pdist").cast(PATTERNS["pdist"]))
        .sort("bus_pdist")
        .join_asof(
            stops.sort("stop_pdist"),
            left_on="bus_pdist",
            right_on="stop_pdist",
            by=["pid", "version", "stpid"],
            strategy="forward",
            check_sortedness=False,
        )
        .select(*ask.key, "stop_pdist")
    )
