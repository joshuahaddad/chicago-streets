"""Stop departures from positions: the `arrivals` table.

Revision ID: 027f8b450d22
Revises: 3b14091610a8
Create Date: 2026-12-15

The rules are design note 0005's. One row is one bus departing one stop on one run: a run is (`vid`, `stsd`,
`stst`), and `visit` counts that stop's visits within the run, so a pattern that passes a stop twice (route 43)
gives two rows. The key leads with `stsd` because a rebuild deletes and inserts one service day. Times are
timezone-naive UTC.

`pid`, `version_first_seen` and `seq` name the stop on the pattern version the bus departed on, so they reference
`pattern_point`. At a run's switch to another `pid` that is the new one.
"""

from alembic import op

revision = "027f8b450d22"
down_revision = "3b14091610a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # arrived_at is null where no kept ping comes before the stop, such as a run's first stop. bracket_s is the
    # seconds between the two pings departed_at was interpolated from. pattern_gap_s is null when the pid has no
    # successful fetch at or before the departure, or none after it.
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


def downgrade() -> None:
    op.execute("DROP TABLE arrivals")
