"""CTA's own predictions for one service day, read from the stored bodies: #54's benchmark, as a polars DataFrame.

A row is one prediction from a `getpredictions` body the predictions poller stored
(`ingest.bus_tracker.cta_predictions`): held at `made_at`, its request's start, it says bus `vid` on run
(`stsd`, `stst`), on route `rt`, reaches stop `stpid` at `predicted_at`. Times are naive UTC.
`datasets.labels.with_labels` gives each its label.

`load` reads the requests in the day's window, the one its labels read positions from (`WINDOW`). Postgres
parses the bodies, and ADBC hands polars the predictions as Arrow, typed as the query's columns. Nothing is
written. Left out:

- a request with an error in `request_log`. The client records `MalformedResponse` for a body that isn't a
  Bus Tracker response, so every body read is JSON. A request that got no body (a timeout) has none to read.
- a prediction whose `vid`, `stpid`, `stsd`, `stst` or `prdtm` is missing or isn't of its type.
- a prediction for another service day's run.
"""

from datetime import date

import polars as pl

from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.labels.labeller import WINDOW

# The body is parsed in the CASE, not filtered in the WHERE, so no plan parses an errored request's body.
# With unixTime=true, `prdtm` is milliseconds since the epoch: 13 digits.
QUERY = """
    SELECT r.request_start_time AS made_at, e->>'vid' AS vid, (e->>'stsd')::date AS stsd,
           (e->>'stst')::integer AS stst, e->>'stpid' AS stpid, e->>'rt' AS rt,
           to_timestamp((e->>'prdtm')::bigint / 1000.0) AT TIME ZONE 'UTC' AS predicted_at
    FROM request_log r
    JOIN raw_body b USING (poll_id, request_number)
    CROSS JOIN LATERAL jsonb_path_query(
        CASE WHEN r.error IS NULL THEN convert_from(b.body, 'UTF8')::jsonb END, '$."bustime-response".prd[*]'
    ) AS e
    WHERE r.call = 'getpredictions' AND r.request_start_time >= $1 AND r.request_start_time < $2
      AND e->>'stsd' = $3 AND e->>'vid' IS NOT NULL AND e->>'stpid' IS NOT NULL
      AND pg_input_is_valid(e->>'stst', 'integer') AND e->>'prdtm' ~ '^[0-9]{13}$'
"""


def load(database_url: str, day: date) -> pl.DataFrame:
    """CTA's predictions for runs of service day `day`, one row a prediction, in no order."""
    start = stop_time_utc(day, 0)
    parameters = (start, start + WINDOW, day.isoformat())
    return pl.read_database_uri(QUERY, database_url, engine="adbc", execute_options={"parameters": parameters})
