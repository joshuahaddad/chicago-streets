"""Request log, raw bodies and positions.

Revision ID: f0c395529990
Revises:
Create Date: 2026-12-04

The tables and their keys are design note 0004's. Every key is taken from the request (`poll_id`, `request_number`)
or from the observation (`vid`, `tmstmp`), never minted by Postgres, so a replayed write inserts nothing. Times are
timezone-naive UTC. There are no indexes beyond the keys until the feature queries are known.
"""

from alembic import op

revision = "f0c395529990"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # One row per request sent, a failed one included: its RequestRecord (design note 0002), without the body.
    op.execute("""
        CREATE TABLE request_log (
            poll_id            uuid      NOT NULL,
            request_number     smallint  NOT NULL,
            call               text      NOT NULL,
            params             jsonb     NOT NULL,
            http_status        smallint,
            error              text,
            request_start_time timestamp NOT NULL,
            request_end_time   timestamp NOT NULL,
            inserted_at        timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'UTC'),
            PRIMARY KEY (poll_id, request_number)
        )
    """)
    # The body as CTA sent it, for a request that got one: the source to rebuild positions from.
    op.execute("""
        CREATE TABLE raw_body (
            poll_id        uuid     NOT NULL,
            request_number smallint NOT NULL,
            body           bytea    COMPRESSION lz4 NOT NULL,
            PRIMARY KEY (poll_id, request_number),
            FOREIGN KEY (poll_id, request_number) REFERENCES request_log
        )
    """)
    # One row per Vehicle field (vehicles.py), and the first request that saw the position.
    op.execute("""
        CREATE TABLE positions (
            vid            text             NOT NULL,
            tmstmp         timestamp        NOT NULL,
            lat            double precision NOT NULL,
            lon            double precision NOT NULL,
            hdg            integer          NOT NULL,
            pid            integer          NOT NULL,
            rt             text             NOT NULL,
            des            text             NOT NULL,
            pdist          integer          NOT NULL,
            dly            boolean          NOT NULL,
            spd            integer,
            tatripid       text             NOT NULL,
            tablockid      text             NOT NULL,
            origtatripno   text             NOT NULL,
            zone           text,
            mode           smallint         NOT NULL,
            psgld          text,
            stopid         text,
            stopstatus     integer,
            timepointid    integer,
            sequence       integer,
            gtfsseq        integer,
            srvtmstmp      timestamp,
            blk            integer,
            stst           integer,
            stsd           date,
            poll_id        uuid             NOT NULL,
            request_number smallint         NOT NULL,
            inserted_at    timestamp        NOT NULL DEFAULT (now() AT TIME ZONE 'UTC'),
            PRIMARY KEY (vid, tmstmp),
            FOREIGN KEY (poll_id, request_number) REFERENCES request_log
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE positions, raw_body, request_log")
