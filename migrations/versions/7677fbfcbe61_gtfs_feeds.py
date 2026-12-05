"""GTFS feeds: a versions table, and one table per file in CTA's feed.

Revision ID: 7677fbfcbe61
Revises: f0c395529990
Create Date: 2026-12-04

The rules are design note 0003's. A version is a full copy of a feed: every table's key starts with `feed_id`, the
hash of the files inside the feed, and every row references the feed's row in `gtfs_feed`. Each table has the
columns of CTA's file, typed. IDs are text, as GTFS defines them. Stop times are integer seconds from the start of the
service day, since they can pass 24:00. Times are timezone-naive UTC. There are no foreign keys between the GTFS
tables, and no indexes beyond the keys until the queries are known.
"""

from alembic import op

revision = "7677fbfcbe61"
down_revision = "f0c395529990"
branch_labels = None
depends_on = None

# Every table below, in the order downgrade drops them.
GTFS_TABLES = (
    "gtfs_agency",
    "gtfs_calendar",
    "gtfs_calendar_dates",
    "gtfs_frequencies",
    "gtfs_routes",
    "gtfs_shapes",
    "gtfs_stop_times",
    "gtfs_stops",
    "gtfs_transfers",
    "gtfs_trips",
    "gtfs_feed",
)


def upgrade() -> None:
    # One row per feed loaded. published_at is the server's Last-Modified, and is null when a feed had none.
    # The service dates are the first and last that the feed's calendar and calendar_dates cover.
    op.execute("""
        CREATE TABLE gtfs_feed (
            feed_id            text      PRIMARY KEY CHECK (feed_id ~ '^[0-9a-f]{64}$'),
            published_at       timestamp,
            fetched_at         timestamp NOT NULL,
            first_service_date date      NOT NULL,
            last_service_date  date      NOT NULL,
            loaded_at          timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_agency (
            feed_id         text NOT NULL REFERENCES gtfs_feed,
            agency_id       text NOT NULL,
            agency_name     text NOT NULL,
            agency_url      text NOT NULL,
            agency_timezone text NOT NULL,
            agency_lang     text,
            agency_phone    text,
            agency_fare_url text,
            PRIMARY KEY (feed_id, agency_id)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_calendar (
            feed_id    text     NOT NULL REFERENCES gtfs_feed,
            service_id text     NOT NULL,
            monday     smallint NOT NULL,
            tuesday    smallint NOT NULL,
            wednesday  smallint NOT NULL,
            thursday   smallint NOT NULL,
            friday     smallint NOT NULL,
            saturday   smallint NOT NULL,
            sunday     smallint NOT NULL,
            start_date date     NOT NULL,
            end_date   date     NOT NULL,
            PRIMARY KEY (feed_id, service_id)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_calendar_dates (
            feed_id        text     NOT NULL REFERENCES gtfs_feed,
            service_id     text     NOT NULL,
            date           date     NOT NULL,
            exception_type smallint NOT NULL,
            PRIMARY KEY (feed_id, service_id, date)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_frequencies (
            feed_id      text    NOT NULL REFERENCES gtfs_feed,
            trip_id      text    NOT NULL,
            start_time   integer NOT NULL,
            end_time     integer NOT NULL,
            headway_secs integer NOT NULL,
            PRIMARY KEY (feed_id, trip_id, start_time)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_routes (
            feed_id          text     NOT NULL REFERENCES gtfs_feed,
            agency_id        text,
            route_id         text     NOT NULL,
            route_short_name text,
            route_long_name  text,
            route_type       smallint NOT NULL,
            route_url        text,
            route_color      text,
            route_text_color text,
            PRIMARY KEY (feed_id, route_id)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_shapes (
            feed_id             text             NOT NULL REFERENCES gtfs_feed,
            shape_id            text             NOT NULL,
            shape_pt_lat        double precision NOT NULL,
            shape_pt_lon        double precision NOT NULL,
            shape_pt_sequence   integer          NOT NULL,
            shape_dist_traveled double precision,
            PRIMARY KEY (feed_id, shape_id, shape_pt_sequence)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_stop_times (
            feed_id             text             NOT NULL REFERENCES gtfs_feed,
            trip_id             text             NOT NULL,
            arrival_time        integer,
            departure_time      integer,
            stop_id             text             NOT NULL,
            stop_sequence       integer          NOT NULL,
            stop_headsign       text,
            pickup_type         smallint,
            shape_dist_traveled double precision,
            PRIMARY KEY (feed_id, trip_id, stop_sequence)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_stops (
            feed_id             text             NOT NULL REFERENCES gtfs_feed,
            stop_id             text             NOT NULL,
            stop_code           text,
            stop_name           text,
            stop_desc           text,
            stop_lat            double precision,
            stop_lon            double precision,
            location_type       smallint,
            parent_station      text,
            wheelchair_boarding smallint,
            PRIMARY KEY (feed_id, stop_id)
        )
    """)
    op.execute("""
        CREATE TABLE gtfs_transfers (
            feed_id       text     NOT NULL REFERENCES gtfs_feed,
            from_stop_id  text     NOT NULL,
            to_stop_id    text     NOT NULL,
            transfer_type smallint NOT NULL,
            PRIMARY KEY (feed_id, from_stop_id, to_stop_id)
        )
    """)
    # direction and schd_trip_id are CTA's columns, outside GTFS. schd_trip_id is the trip ID without the pick prefix.
    op.execute("""
        CREATE TABLE gtfs_trips (
            feed_id               text     NOT NULL REFERENCES gtfs_feed,
            route_id              text     NOT NULL,
            service_id            text     NOT NULL,
            trip_id               text     NOT NULL,
            direction_id          smallint,
            block_id              text,
            shape_id              text,
            direction             text,
            wheelchair_accessible smallint,
            schd_trip_id          text,
            PRIMARY KEY (feed_id, trip_id)
        )
    """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(GTFS_TABLES)}")
