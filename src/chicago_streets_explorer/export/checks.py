"""The checks every export runs on itself. Their results are in the day's manifest."""

import polars as pl

from chicago_streets_explorer.manifest import Check
from chicago_streets_explorer.verdicts import VERDICTS

VISIT = ("vid", "stst", "stpid", "visit")
EVENT_VALUES = ("seq", "pid", "version", "arrived_at", "departed_at", "bracket_s")


def equal_counts(name: str, **counts: int) -> Check:
    """A check that every count is the same."""
    return Check(name=name, ok=len(set(counts.values())) == 1, counts=counts, examples=[])


def one_verdict_a_ping(pings: pl.DataFrame) -> Check:
    """Every ping is there once, with one of the known verdicts."""
    unknown = pings.filter(~pl.col("verdict").is_in(VERDICTS) | pl.col("verdict").is_null()).height
    repeated = pings.height - pings.select("vid", "tmstmp").unique().height
    counts = {"pings": pings.height, "without_a_verdict": unknown, "repeated": repeated}
    return Check(name="one_verdict_a_ping", ok=not unknown and not repeated, counts=counts, examples=[])


def departures_match(events: pl.DataFrame, labels: pl.DataFrame) -> Check:
    """The departures the pings give now equal the labels that aren't withdrawn, in every value."""
    labels = labels.select(*VISIT, *EVENT_VALUES)
    both = events.select(*VISIT, *EVENT_VALUES).join(labels, on=VISIT, how="inner", suffix="_label")
    same = pl.all_horizontal(pl.col(c).eq_missing(pl.col(f"{c}_label")) for c in EVENT_VALUES)
    differing = {
        "only_from_pings": events.join(labels, on=VISIT, how="anti"),
        "only_in_labels": labels.join(events, on=VISIT, how="anti"),
        "different_values": both.filter(~same),
    }
    counts = {"from_pings": events.height, "labels": labels.height, "equal": both.filter(same).height}
    counts |= {name: rows.height for name, rows in differing.items()}
    examples = [
        f"{name}: {vid}/{stst} stop {stpid} visit {visit}"
        for name, rows in differing.items()
        for vid, stst, stpid, visit in rows.select(VISIT).sort(VISIT).head(5).iter_rows()
    ]
    return Check(name="departures_match", ok=not examples, counts=counts, examples=examples)
