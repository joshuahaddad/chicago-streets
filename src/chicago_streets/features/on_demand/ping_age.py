"""How old a bus's last known position is when it is asked about. An on-demand feature."""

import polars as pl

from chicago_streets.contracts import TIME, Columns, Contract, Need, contract, pick


def key(ask: Contract) -> tuple[str, ...]:
    return ask.key


def columns(ask: Contract) -> Columns:
    return {**pick(ask.columns, *ask.key), "ping_age_s": pl.Int64}


def needs(ask: Contract) -> dict[str, Need]:
    return {"joined": Need(key=ask.key, columns={"made_at": TIME, "tmstmp": TIME})}


@contract(key=key, columns=columns, needs=needs)
def ping_age(joined: pl.LazyFrame, ask: Contract) -> pl.LazyFrame:
    """Whole seconds from when the bus was there to `made_at`. Null when it has no recent ping."""
    return joined.select(*ask.key, ping_age_s=(pl.col("made_at") - pl.col("tmstmp")).dt.total_seconds())
