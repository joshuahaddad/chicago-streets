"""`pattern_version.inserted_at`: when each version was stored.

Revision ID: e4a7c9d2b6f8
Revises: d8f1b6c3a940
Create Date: 2026-12-29

A pid's first version is backdated to its first position, so `first_seen` can be days before anyone had the pattern.
A version already stored takes the `inserted_at` of the request that stored it, as both were one transaction: the
first good one for its pid sent at or after its `first_seen`.
"""

from alembic import op

revision = "e4a7c9d2b6f8"
down_revision = "d8f1b6c3a940"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE pattern_version ADD COLUMN inserted_at timestamp")
    op.execute("""
        WITH fetched AS MATERIALIZED (
            SELECT unnest(string_to_array(params->>'pid', ','))::integer AS pid, request_start_time, inserted_at
            FROM request_log
            WHERE call = 'getpatterns' AND error IS NULL
        ), stored AS (
            SELECT DISTINCT ON (v.pid, v.first_seen) v.pid, v.first_seen, f.inserted_at
            FROM pattern_version v JOIN fetched f ON f.pid = v.pid AND f.request_start_time >= v.first_seen
            ORDER BY v.pid, v.first_seen, f.request_start_time
        )
        UPDATE pattern_version v SET inserted_at = stored.inserted_at
        FROM stored
        WHERE v.pid = stored.pid AND v.first_seen = stored.first_seen
    """)
    op.execute("""
        ALTER TABLE pattern_version
            ALTER COLUMN inserted_at SET DEFAULT (now() AT TIME ZONE 'UTC'),
            ALTER COLUMN inserted_at SET NOT NULL
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE pattern_version DROP COLUMN inserted_at")
