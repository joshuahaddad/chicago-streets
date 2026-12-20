"""The predictions to score: one temporary table every predictor writes its rows to.

A row is one predictor's prediction, made at `made_at`, that bus `vid` on run (`stsd`, `stst`) leaves stop
`stpid` at `predicted_at`. `made_at` is when we held the prediction, so it's the time a feature could have
been read. Times are naive UTC. The table lives as long as the connection, and nothing is written to the
database's own tables.

`create` makes it empty, `add` copies rows in from Python (a trained model, a baseline), and `load_cta`
fills one service day of CTA's own predictions from the stored `getpredictions` bodies, in Postgres.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

import psycopg

from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.labels.arrivals import WINDOW

CTA = "cta"

CREATE = """
    DROP TABLE IF EXISTS pg_temp.predictions;
    CREATE TEMPORARY TABLE predictions (
        predictor    text      NOT NULL,
        made_at      timestamp NOT NULL,
        vid          text      NOT NULL,
        stsd         date      NOT NULL,
        stst         integer   NOT NULL,
        stpid        text      NOT NULL,
        predicted_at timestamp NOT NULL
    )
"""
COPY_ROWS = "COPY predictions (predictor, made_at, vid, stsd, stst, stpid, predicted_at) FROM STDIN"
# CTA's own predictions for one service day, held at the request's start. With unixTime=true, `prdtm` is
# milliseconds since the epoch. A body with no `prd` (every bus with "No data found") gives no row.
LOAD_CTA = """
    INSERT INTO predictions (predictor, made_at, vid, stsd, stst, stpid, predicted_at)
    SELECT %(predictor)s, r.request_start_time, p->>'vid', (p->>'stsd')::date, (p->>'stst')::integer, p->>'stpid',
           to_timestamp((p->>'prdtm')::bigint / 1000.0) AT TIME ZONE 'UTC'
    FROM request_log r
    JOIN raw_body b USING (poll_id, request_number)
    CROSS JOIN LATERAL jsonb_array_elements(convert_from(b.body, 'UTF8')::jsonb -> 'bustime-response' -> 'prd') p
    WHERE r.call = 'getpredictions' AND r.request_start_time >= %(start)s AND r.request_start_time < %(end)s
      AND (p->>'stsd')::date = %(day)s
"""


@dataclass(frozen=True, kw_only=True)
class Predicted:
    """One prediction of one predictor: bus `vid` on run (`stsd`, `stst`) leaves `stpid` at `predicted_at`."""

    predictor: str
    made_at: datetime
    vid: str
    stsd: date
    stst: int
    stpid: str
    predicted_at: datetime


def create(conn: psycopg.Connection) -> None:
    """Make the connection's `predictions` table, empty: any rows from before are dropped."""
    conn.execute(CREATE)


def add(conn: psycopg.Connection, rows: Iterable[Predicted]) -> None:
    """Copy `rows` into `predictions`."""
    with conn.cursor() as cursor, cursor.copy(COPY_ROWS) as copy:
        for row in rows:
            copy.write_row((row.predictor, row.made_at, row.vid, row.stsd, row.stst, row.stpid, row.predicted_at))


def load_cta(conn: psycopg.Connection, day: date) -> int:
    """Add CTA's predictions for runs of service day `day`, from requests in the day's window; return how many.

    The window is the one the labels read positions from: from the service day's start, `WINDOW` long.
    """
    start = stop_time_utc(day, 0)
    cursor = conn.execute(LOAD_CTA, {"predictor": CTA, "start": start, "end": start + WINDOW, "day": day})
    return cursor.rowcount
