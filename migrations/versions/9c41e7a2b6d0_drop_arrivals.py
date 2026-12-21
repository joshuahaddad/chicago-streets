"""The `arrivals` table dropped: labels are read from `departure_seen`.

Revision ID: 9c41e7a2b6d0
Revises: 507d1063d3d4
Create Date: 2026-12-20

Design note 0008: a departure's label is its newest row in `departure_seen`, unless that row withdraws it.
`datasets.labels` reads it there, so one builder makes both the label and what features read of a departure.

The table's rows aren't copied: `departure_seen` is rebuilt from positions. The upgrade refuses while the table
holds a service day that `departure_seen` doesn't, so no built day is lost. The downgrade brings the table back
empty.
"""

from alembic import op

revision = "9c41e7a2b6d0"
down_revision = "507d1063d3d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE missing text;
        BEGIN
            SELECT string_agg(stsd::text, ', ' ORDER BY stsd) INTO missing
            FROM (SELECT stsd FROM arrivals EXCEPT SELECT stsd FROM departure_seen) AS days;
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'arrivals holds service days departure_seen does not: %. Build them first.', missing;
            END IF;
        END $$
    """)
    op.execute("DROP TABLE arrivals")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE arrivals (
            stsd               date             NOT NULL,
            vid                text             NOT NULL,
            stst               integer          NOT NULL,
            stpid              text             NOT NULL,
            visit              smallint         NOT NULL CHECK (visit >= 1),
            pid                integer          NOT NULL,
            version_first_seen timestamp        NOT NULL,
            seq                integer          NOT NULL,
            arrived_at         timestamp,
            departed_at        timestamp        NOT NULL,
            bracket_s          double precision NOT NULL CHECK (bracket_s > 0),
            pattern_gap_s      double precision,
            pattern_backfilled boolean          NOT NULL,
            PRIMARY KEY (stsd, vid, stst, stpid, visit),
            FOREIGN KEY (pid, version_first_seen, seq) REFERENCES pattern_point,
            CHECK (arrived_at <= departed_at)
        )
    """)
