"""`run_trip`: each run's trip in each feed that covers its service day.

Revision ID: b3e8f5a1c2d7
Revises: 9c41e7a2b6d0
Create Date: 2026-12-22

Design note 0008's second table of derived facts. A run is Bus Tracker's route, service day (`stsd`) and
scheduled start (`stst`), with one row for each pattern (`pid`) it reported, because the pid breaks a tie between
trips. `trip_id` is null when no single trip of the feed matches. `known_at` is the feed's `fetched_at`: the run's
trip as known at a time is its row with the newest `known_at` at or before then.
"""

from alembic import op

revision = "b3e8f5a1c2d7"
down_revision = "9c41e7a2b6d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE run_trip (
            stsd     date      NOT NULL,
            rt       text      NOT NULL,
            stst     integer   NOT NULL,
            pid      integer   NOT NULL,
            feed_id  text      NOT NULL REFERENCES gtfs_feed,
            trip_id  text,
            known_at timestamp NOT NULL,
            PRIMARY KEY (stsd, rt, stst, pid, feed_id),
            FOREIGN KEY (feed_id, trip_id) REFERENCES gtfs_trips
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE run_trip")
