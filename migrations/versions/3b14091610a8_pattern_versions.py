"""Bus Tracker patterns, versioned, and the view that pairs each position with its version.

Revision ID: 3b14091610a8
Revises: 7677fbfcbe61
Create Date: 2026-12-13

The rules are design note 0006's. A version is a run of identical content for one `pid`, keyed by when it was first
seen, and its points are a second table under the same key. Times are timezone-naive UTC. A pid's versions may not
overlap in time (an exclusion constraint, which needs btree_gist), so a position falls in at most one of them.

`position_version` is a plain view, so Postgres inlines it and a caller's filters on `positions` still reach that
table's indexes. It pairs each position with the version of its `pid` whose `first_seen` <= `tmstmp` <= `last_seen`,
and gives `version_first_seen` null when the position falls in a gap between versions.
"""

from alembic import op

revision = "3b14091610a8"
down_revision = "7677fbfcbe61"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # `pid WITH =` in the exclusion constraint needs a GiST operator class for integers.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    # One row per run of identical content. content_hash is a SHA-256 of what this row and its points hold; it
    # detects a change and isn't the key. ln is the pattern's length in feet, for the backdating check.
    op.execute("""
        CREATE TABLE pattern_version (
            pid          integer          NOT NULL,
            first_seen   timestamp        NOT NULL,
            last_seen    timestamp        NOT NULL,
            content_hash text             NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
            rtdir        text             NOT NULL,
            dtrid        text,
            ln           double precision NOT NULL,
            PRIMARY KEY (pid, first_seen),
            CHECK (first_seen <= last_seen),
            EXCLUDE USING gist (pid WITH =, tsrange(first_seen, last_seen, '[]') WITH &&)
        )
    """)
    # One row per point of a version, in seq order. A waypoint (W) has no stop and no pdist.
    op.execute("""
        CREATE TABLE pattern_point (
            pid        integer          NOT NULL,
            first_seen timestamp        NOT NULL,
            seq        integer          NOT NULL,
            typ        text             NOT NULL CHECK (typ IN ('S', 'W')),
            stpid      text,
            stpnm      text,
            lat        double precision NOT NULL,
            lon        double precision NOT NULL,
            pdist      double precision,
            PRIMARY KEY (pid, first_seen, seq),
            FOREIGN KEY (pid, first_seen) REFERENCES pattern_version,
            CHECK (
                (typ = 'S' AND stpid IS NOT NULL AND stpnm IS NOT NULL AND pdist IS NOT NULL)
                OR (typ = 'W' AND stpid IS NULL AND stpnm IS NULL AND pdist IS NULL)
            )
        )
    """)
    op.execute("""
        CREATE VIEW position_version AS
        SELECT p.*, v.first_seen AS version_first_seen
        FROM positions p
        LEFT JOIN pattern_version v
            ON v.pid = p.pid AND p.tmstmp BETWEEN v.first_seen AND v.last_seen
    """)


def downgrade() -> None:
    op.execute("DROP VIEW position_version")
    op.execute("DROP TABLE pattern_point, pattern_version")
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
