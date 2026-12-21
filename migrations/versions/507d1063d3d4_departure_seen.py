"""Departures as they became known: the `departure_seen` table.

Revision ID: 507d1063d3d4
Revises: 22d263bfce7b
Create Date: 2026-12-20

The rules are design note 0008's. One row is what became known at `known_at` about one bus departing one stop on
one run: `arrivals`' key and columns, with `known_at` added to the key. A departure whose value changed later has
a later row, and a read as of t takes each key's newest row with `known_at` at or before t. A row with
`departed_at` null says the departure was withdrawn: from then the run no longer has it, and the row holds no
other value. Times are timezone-naive UTC.
"""

from alembic import op

revision = "507d1063d3d4"
down_revision = "22d263bfce7b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The first CHECK after the arrival's makes a row whole or withdrawn. The second keeps the two columns that
    # may be null on a whole row (see `arrivals`) null on a withdrawn one.
    op.execute("""
        CREATE TABLE departure_seen (
            stsd               date             NOT NULL,
            vid                text             NOT NULL,
            stst               integer          NOT NULL,
            stpid              text             NOT NULL,
            visit              smallint         NOT NULL CHECK (visit >= 1),
            known_at           timestamp        NOT NULL,
            pid                integer,
            version_first_seen timestamp,
            seq                integer,
            arrived_at         timestamp,
            departed_at        timestamp,
            bracket_s          double precision CHECK (bracket_s > 0),
            pattern_gap_s      double precision,
            pattern_backfilled boolean,
            PRIMARY KEY (stsd, vid, stst, stpid, visit, known_at),
            FOREIGN KEY (pid, version_first_seen, seq) REFERENCES pattern_point,
            CHECK (arrived_at <= departed_at),
            CHECK (num_nonnulls(pid, version_first_seen, seq, departed_at, bracket_s, pattern_backfilled) IN (0, 6)),
            CHECK (departed_at IS NOT NULL OR num_nonnulls(arrived_at, pattern_gap_s) = 0)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE departure_seen")
