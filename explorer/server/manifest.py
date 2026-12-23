"""What a day's `manifest.json` holds: the exporter writes it and the API reads it."""

from typing import TypedDict


class Check(TypedDict):
    """One check an export ran on itself: whether it passed, and the counts it compared."""

    name: str
    ok: bool
    counts: dict[str, int]
    examples: list[str]


class Manifest(TypedDict):
    """A finished export. `exported_at` is epoch milliseconds, and `rows` counts each Parquet file's rows, but
    `labels` leaves out the `withdrawn` ones. `peak_memory_mb` is the main process's, not its workers'."""

    day: str
    exported_at: int
    rows: dict[str, int]
    routes: int
    withdrawn: int
    verdicts: dict[str, int]
    runs_without_a_trip: int
    runs_on_two_routes: int
    labels_without_a_schedule: int
    pings_outside_the_window: int
    pings_without_a_run: int
    feed_id: str | None
    checks_ok: bool
    checks: list[Check]
    seconds: float
    peak_memory_mb: int
