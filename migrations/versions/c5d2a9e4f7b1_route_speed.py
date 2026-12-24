"""`route_speed`: each route's speed on each service day, the first batch feature.

Revision ID: c5d2a9e4f7b1
Revises: b3e8f5a1c2d7
Create Date: 2026-12-24

A row is a feature row as note 0008 shapes them: its key (`rt`), its value and `known_at`, when it could first be
used. `route_fps` is feet a second. `stsd` is the service day it was computed from. Rows are only added: a day built
again gets new rows with a later `known_at`.
"""

from alembic import op

revision = "c5d2a9e4f7b1"
down_revision = "b3e8f5a1c2d7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE route_speed (
            stsd      date             NOT NULL,
            rt        text             NOT NULL,
            route_fps double precision NOT NULL,
            known_at  timestamp        NOT NULL,
            PRIMARY KEY (stsd, rt, known_at)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE route_speed")
