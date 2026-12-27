"""`ingest_daily`: a plain view of what each day of ingestion asked CTA for, got and missed.

Revision ID: d8f1b6c3a940
Revises: c5d2a9e4f7b1
Create Date: 2026-12-26

One row per complete Chicago day, from the day after the first request to yesterday. A request belongs to the day it
started. A day with no requests still gets a row, so an outage shows as missed minutes, not as a missing day.

The `ingest_latency` columns read all of `positions`, which has no index on time. A query that names none of them skips
that read, so name the columns you want instead of `SELECT *`.
"""

from alembic import op

revision = "d8f1b6c3a940"
down_revision = "c5d2a9e4f7b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE VIEW ingest_daily AS
        WITH request AS (
            SELECT (request_start_time AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago')::date AS day,
                   date_trunc('minute', request_start_time) AS minute,
                   call = 'getvehicles' AS is_positions,
                   error IS NOT NULL AS failed,
                   octet_length(body) AS received_bytes,  -- as CTA sent it
                   pg_column_size(body) AS stored_bytes   -- as Postgres keeps it (lz4)
            FROM request_log
            LEFT JOIN raw_body USING (poll_id, request_number)
        ),
        calendar AS (
            SELECT day::date AS day,
                   -- 1,440, except on the two days a year the clocks change.
                   (extract(epoch FROM (day + interval '1 day') AT TIME ZONE 'America/Chicago'
                                     - day AT TIME ZONE 'America/Chicago') / 60)::integer AS minutes
            FROM generate_series(
                (SELECT min(day) + 1 FROM request)::timestamp,
                ((now() AT TIME ZONE 'America/Chicago')::date - 1)::timestamp,
                interval '1 day'
            ) AS day
        ),
        daily AS (
            SELECT day,
                   count(*) AS requests,
                   count(*) FILTER (WHERE failed) AS failed_requests,
                   count(DISTINCT minute) FILTER (WHERE is_positions AND NOT failed) AS covered_minutes,
                   sum(received_bytes) AS received_bytes,
                   sum(received_bytes) FILTER (WHERE is_positions) AS positions_received_bytes,
                   sum(stored_bytes) AS stored_body_bytes
            FROM request
            GROUP BY day
        ),
        latency AS (
            SELECT (request_start_time AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago')::date AS day,
                   percentile_cont(ARRAY[0.5, 0.9, 0.99]) WITHIN GROUP (
                       ORDER BY extract(epoch FROM positions.inserted_at - tmstmp)::double precision
                   ) AS seconds
            FROM positions
            JOIN request_log USING (poll_id, request_number)
            GROUP BY 1
        )
        SELECT day,
               to_char(day, 'Dy') AS weekday,
               -- Coverage: minutes in which no getvehicles request succeeded, for any route group.
               minutes - coalesce(covered_minutes, 0) AS missed_minutes,
               coalesce(requests, 0) AS requests,
               coalesce(failed_requests, 0) AS failed_requests,
               -- API budget: the key allows 100,000 requests a day, all calls together.
               round(coalesce(requests, 0) / 100000.0, 3) AS budget_used,
               -- Body sizes in GB (10^9 bytes): as CTA sent them, getvehicles' share, and as Postgres keeps them.
               round(coalesce(received_bytes, 0) / 1e9, 3) AS received_gb,
               round(coalesce(positions_received_bytes, 0) / 1e9, 3) AS positions_received_gb,
               round(coalesce(stored_body_bytes, 0) / 1e9, 3) AS stored_body_gb,
               -- Outage headroom: days like this one that fit under Redis's 4 GiB cap. Only getvehicles goes through
               -- Redis, at 2.70 bytes of memory per byte of body (measured 2026-12-26). Null on a day with no bodies.
               round(4 * 1024::numeric ^ 3 / nullif(positions_received_bytes * 2.70, 0), 2) AS redis_headroom_days,
               -- Seconds from a bus's report (tmstmp, CTA's clock) to the start of the transaction that stored it.
               -- Null on a day with no positions, which these can't show: read them with missed_minutes.
               round(seconds[1]::numeric, 1) AS ingest_latency_p50,
               round(seconds[2]::numeric, 1) AS ingest_latency_p90,
               round(seconds[3]::numeric, 1) AS ingest_latency_p99
        FROM calendar
        LEFT JOIN daily USING (day)
        LEFT JOIN latency USING (day)
    """)


def downgrade() -> None:
    op.execute("DROP VIEW ingest_daily")
