"""GTFS feeds refused at load: `gtfs_feed_refused`.

Revision ID: 22d263bfce7b
Revises: 027f8b450d22
Create Date: 2026-12-18

The rules are design note 0003's. One row is one fetch whose feed `load_feed` refused with `GtfsFeedError`. It is a
table of its own, not a status on `gtfs_feed`, so the as-of queries, which read `gtfs_feed`, never see a refused
feed. The daily fetch's If-Modified-Since takes the newest `published_at` here and in `gtfs_feed`, so a refused feed
is not downloaded again. Times are timezone-naive UTC.
"""

from alembic import op

revision = "22d263bfce7b"
down_revision = "027f8b450d22"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # published_at is the server's Last-Modified, and is null when it sent none: such a refusal doesn't move
    # If-Modified-Since, so the feed is fetched again the next day. error is the exception's class, message its text,
    # which names the file, line and column.
    op.execute("""
        CREATE TABLE gtfs_feed_refused (
            feed_id      text      NOT NULL CHECK (feed_id ~ '^[0-9a-f]{64}$'),
            published_at timestamp,
            fetched_at   timestamp NOT NULL,
            error        text      NOT NULL,
            message      text      NOT NULL,
            PRIMARY KEY (feed_id, fetched_at)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE gtfs_feed_refused")
