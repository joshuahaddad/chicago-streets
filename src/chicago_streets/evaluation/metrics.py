"""Each predictor's error against the `arrivals` labels: overall and by slice, and the predictions left out.

A prediction is scored against the visit to its stop on its run (`stsd`, `vid`, `stst`, `stpid`) that departs
first at or after `made_at`: a stop passed twice (route 43) is scored against the visit still to come. A
predictor can hold two predictions for such a stop at one `made_at`, one for each visit, as CTA does. They
are taken in `predicted_at` order against the visits still to come, in order. Where there are more of them
than visits still to come, the earliest are for visits the labels say have departed, and are left out. The
target is the visit's `departed_at`, or its `arrived_at`. The horizon is the target less `made_at`, and the
error is `predicted_at` less the target, so a positive error is a prediction late.

A prediction is left out, for the first of these reasons that holds (`REASONS`): its stop has no label on its
run; every visit departed before `made_at`; the label's pattern went unconfirmed more than `MAX_PATTERN_GAP`
around it (note 0005; an unknown gap is kept); the target is `arrived_at` and the label has none; the bus had
arrived before `made_at`; the horizon is `HORIZON` or more (note 0007). The horizon runs to the actual time,
so a late bus is cut sooner than an early one: the 20–30 minute band keeps a prediction's early misses and loses
its late ones.

`score` reads the predictions in the connection's `predictions` table (`predictions.create`) and returns a
`Report`. Its temporary tables live as long as the connection.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

import psycopg
from psycopg import sql

from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.labels.arrivals import WINDOW


class Target(StrEnum):
    """What a prediction is scored against: the label's departure, or its arrival."""

    DEPARTED = "departed"
    ARRIVED = "arrived"


TARGET_COLUMNS = {Target.DEPARTED: "departed_at", Target.ARRIVED: "arrived_at"}

MAX_PATTERN_GAP = timedelta(hours=2)  # Two hourly sweeps of the watcher (note 0005).


@dataclass(frozen=True, kw_only=True)
class Band:
    """A half-open range of seconds, [`start_s`, `end_s`), and how a report names it."""

    label: str
    start_s: float
    end_s: float


# The horizon slices, in minutes from `made_at`. Their end is the horizon (note 0007).
HORIZON_BANDS = (
    Band(label="0–2 min", start_s=0, end_s=120),
    Band(label="2–5 min", start_s=120, end_s=300),
    Band(label="5–10 min", start_s=300, end_s=600),
    Band(label="10–20 min", start_s=600, end_s=1200),
    Band(label="20–30 min", start_s=1200, end_s=1800),
)
HORIZON = timedelta(seconds=HORIZON_BANDS[-1].end_s)
# The label's bracket: the seconds between the two pings its departure was interpolated from (note 0005).
BRACKET_BANDS = (
    Band(label="< 60 s", start_s=0, end_s=60),
    Band(label="60–180 s", start_s=60, end_s=180),
    Band(label="≥ 180 s", start_s=180, end_s=float("inf")),
)

NO_LABEL = "no label"
ALREADY_DEPARTED = "already departed"
PATTERN_GAP = "pattern gap"
NO_ARRIVAL = "no arrived_at"
ALREADY_ARRIVED = "already arrived"
BEYOND_HORIZON = "horizon ≥ 30 min"
REASONS = (NO_LABEL, ALREADY_DEPARTED, PATTERN_GAP, NO_ARRIVAL, ALREADY_ARRIVED, BEYOND_HORIZON)

OVERALL = "overall"
DIMENSIONS = (OVERALL, "horizon", "route", "hour", "first stop", "bracket")

# Any tables of an earlier `score` on the connection.
DROP = "DROP TABLE IF EXISTS pg_temp.bands, pg_temp.routes, pg_temp.scored"
BANDS = """
    CREATE TEMPORARY TABLE bands (
        kind    text             NOT NULL,
        ord     integer          NOT NULL,
        label   text             NOT NULL,
        start_s double precision NOT NULL,
        end_s   double precision NOT NULL
    )
"""
ADD_BAND = "INSERT INTO bands (kind, ord, label, start_s, end_s) VALUES (%s, %s, %s, %s, %s)"
# A pid runs one route: its route is read from the day's positions, the window the labels were built from.
ROUTES = """
    CREATE TEMPORARY TABLE routes AS
    SELECT pid, min(rt) AS rt FROM positions WHERE tmstmp >= %(start)s AND tmstmp < %(end)s AND stsd = %(day)s
    GROUP BY pid
"""
# Each prediction with the visit it is scored against, and why it's left out, if it is. Predictions made
# together for one stop on one run are matched to the visits still to come in order, from the last back.
SCORED = """
    CREATE TEMPORARY TABLE scored AS
    SELECT p.predictor, p.made_at, p.predicted_at, v.pid, v.version_first_seen, v.seq, v.bracket_s, v.target,
           CASE
               WHEN v.departed_at IS NULL AND NOT EXISTS (
                   SELECT FROM arrivals a
                   WHERE a.stsd = p.stsd AND a.vid = p.vid AND a.stst = p.stst AND a.stpid = p.stpid
               ) THEN {no_label}
               WHEN v.departed_at IS NULL THEN {already_departed}
               WHEN v.pattern_gap_s > {max_gap} THEN {pattern_gap}
               WHEN v.target IS NULL THEN {no_arrival}
               WHEN v.target < p.made_at THEN {already_arrived}
               WHEN v.target >= p.made_at + {horizon} THEN {beyond_horizon}
           END AS excluded
    FROM (
        SELECT *,
               row_number() OVER together AS nth,
               count(*) OVER (PARTITION BY predictor, made_at, vid, stsd, stst, stpid) AS made_together
        FROM predictions
        WINDOW together AS (PARTITION BY predictor, made_at, vid, stsd, stst, stpid ORDER BY predicted_at)
    ) p
    LEFT JOIN LATERAL (
        SELECT u.pid, u.version_first_seen, u.seq, u.bracket_s, u.pattern_gap_s, u.departed_at, u.{target} AS target
        FROM (
            SELECT a.*, row_number() OVER (ORDER BY a.departed_at) AS nth, count(*) OVER () AS to_come
            FROM arrivals a
            WHERE a.stsd = p.stsd AND a.vid = p.vid AND a.stst = p.stst AND a.stpid = p.stpid
              AND a.departed_at >= p.made_at
        ) u
        WHERE u.nth = p.nth - greatest(p.made_together - u.to_come, 0)
    ) v ON true
"""
EXCLUDED = "SELECT predictor, excluded, count(*) FROM scored GROUP BY predictor, excluded"
# The scored predictions' metrics, overall and by each slice. A row's `dimension` is the slice its grouping
# set keeps; `ord` sorts the values within it.
METRICS = """
    WITH kept AS (
        SELECT s.predictor,
               extract(epoch FROM s.predicted_at - s.target)::double precision AS error_s,
               h.ord AS horizon_ord, h.label AS horizon,
               coalesce(r.rt, '?') AS route,
               extract(hour FROM s.made_at AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago')::integer AS hour,
               s.seq = f.first_seq AS first_stop,
               b.ord AS bracket_ord, b.label AS bracket
        FROM scored s
        JOIN bands h ON h.kind = 'horizon'
                    AND extract(epoch FROM s.target - s.made_at) >= h.start_s
                    AND extract(epoch FROM s.target - s.made_at) < h.end_s
        JOIN bands b ON b.kind = 'bracket' AND s.bracket_s >= b.start_s AND s.bracket_s < b.end_s
        JOIN (
            SELECT pid, first_seen, min(seq) AS first_seq FROM pattern_point WHERE typ = 'S' GROUP BY pid, first_seen
        ) f ON f.pid = s.pid AND f.first_seen = s.version_first_seen
        LEFT JOIN routes r ON r.pid = s.pid
        WHERE s.excluded IS NULL
    )
    SELECT predictor,
           CASE
               WHEN GROUPING(horizon) = 0 THEN 'horizon'
               WHEN GROUPING(route) = 0 THEN 'route'
               WHEN GROUPING(hour) = 0 THEN 'hour'
               WHEN GROUPING(first_stop) = 0 THEN 'first stop'
               WHEN GROUPING(bracket) = 0 THEN 'bracket'
               ELSE 'overall'
           END AS dimension,
           coalesce(horizon, route, lpad(hour::text, 2, '0'),
                    CASE WHEN first_stop THEN 'first stop' WHEN NOT first_stop THEN 'other stops' END,
                    bracket, 'all') AS value,
           coalesce(horizon_ord, bracket_ord, hour, (NOT first_stop)::integer,
                    nullif(regexp_replace(route, '\\D', '', 'g'), '')::integer) AS ord,
           count(*), avg(abs(error_s)), percentile_cont(0.9) WITHIN GROUP (ORDER BY abs(error_s)), avg(error_s)
    FROM kept
    GROUP BY GROUPING SETS (
        (predictor), (predictor, horizon_ord, horizon), (predictor, route), (predictor, hour),
        (predictor, first_stop), (predictor, bracket_ord, bracket)
    )
"""


@dataclass(frozen=True, kw_only=True)
class Metrics:
    """Errors over `n` predictions, in seconds: mean absolute, 90th percentile of absolute, and mean signed."""

    n: int
    mae_s: float
    p90_s: float
    bias_s: float


@dataclass(frozen=True, kw_only=True)
class Slice:
    """One predictor's metrics on one value of one dimension (`DIMENSIONS`); "overall" has the value "all"."""

    predictor: str
    dimension: str
    value: str
    metrics: Metrics


@dataclass(frozen=True, kw_only=True)
class Counts:
    """One predictor's predictions: how many there were, how many were scored, and how many each reason left out."""

    predictor: str
    predictions: int
    scored: int
    excluded: tuple[tuple[str, int], ...]


@dataclass(frozen=True, kw_only=True)
class Report:
    """What `score` found for service day `day` against `target`: each predictor's counts and slices, in order."""

    day: date
    target: Target
    counts: tuple[Counts, ...]
    slices: tuple[Slice, ...]


def score(conn: psycopg.Connection, day: date, target: Target = Target.DEPARTED) -> Report:
    """Score every prediction in the connection's `predictions` table against `target`, for service day `day`.

    `day` sets the window routes are read from: the predictions are those `predictions` holds.
    """
    conn.execute(DROP)
    write_bands(conn)
    start = stop_time_utc(day, 0)
    conn.execute(ROUTES, {"start": start, "end": start + WINDOW, "day": day})
    conn.execute(
        sql.SQL(SCORED).format(
            target=sql.Identifier(TARGET_COLUMNS[target]),
            max_gap=sql.Literal(MAX_PATTERN_GAP.total_seconds()),
            horizon=sql.Literal(HORIZON),
            no_label=sql.Literal(NO_LABEL),
            already_departed=sql.Literal(ALREADY_DEPARTED),
            pattern_gap=sql.Literal(PATTERN_GAP),
            no_arrival=sql.Literal(NO_ARRIVAL),
            already_arrived=sql.Literal(ALREADY_ARRIVED),
            beyond_horizon=sql.Literal(BEYOND_HORIZON),
        )
    )
    return Report(day=day, target=target, counts=read_counts(conn), slices=read_slices(conn))


def write_bands(conn: psycopg.Connection) -> None:
    """Make the `bands` table from `HORIZON_BANDS` and `BRACKET_BANDS`."""
    conn.execute(BANDS)
    with conn.cursor() as cursor:
        cursor.executemany(
            ADD_BAND,
            [
                (kind, position, band.label, band.start_s, band.end_s)
                for kind, bands in (("horizon", HORIZON_BANDS), ("bracket", BRACKET_BANDS))
                for position, band in enumerate(bands)
            ],
        )


def read_counts(conn: psycopg.Connection) -> tuple[Counts, ...]:
    """Each predictor's predictions, scored, and left out by each reason in `REASONS` (0 where none were)."""
    by_reason: dict[str, dict[str | None, int]] = {}
    for predictor, reason, n in conn.execute(EXCLUDED).fetchall():
        by_reason.setdefault(predictor, {})[reason] = n
    return tuple(
        Counts(
            predictor=predictor,
            predictions=sum(counts.values()),
            scored=counts.get(None, 0),
            excluded=tuple((reason, counts.get(reason, 0)) for reason in REASONS),
        )
        for predictor, counts in sorted(by_reason.items())
    )


def read_slices(conn: psycopg.Connection) -> tuple[Slice, ...]:
    """Each predictor's metrics overall and by each slice, in `DIMENSIONS` order and each slice's own order."""
    rows = conn.execute(METRICS).fetchall()
    rows.sort(key=lambda r: (r[0], DIMENSIONS.index(r[1]), r[3] if r[3] is not None else -1, r[2]))
    return tuple(
        Slice(
            predictor=predictor,
            dimension=dimension,
            value=value,
            metrics=Metrics(n=n, mae_s=mae, p90_s=p90, bias_s=bias),
        )
        for predictor, dimension, value, _, n, mae, p90, bias in rows
    )
