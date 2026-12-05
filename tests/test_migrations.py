"""The schema the migrations in migrations/versions build.

Design note 0004's request log, raw bodies and positions, and note 0003's GTFS feeds.
"""

import dataclasses

import psycopg
import pytest
from alembic.config import main as alembic_cli
from conftest import REPO

from chicago_streets.ingest.bus_tracker.vehicles import Vehicle


def primary_keys(conninfo):
    """Each public table's primary-key columns, in key order."""
    with psycopg.connect(conninfo) as conn:
        rows = conn.execute("""
            SELECT t.relname, a.attname
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, n)
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
            WHERE c.contype = 'p' AND c.connamespace = 'public'::regnamespace
            ORDER BY 1, k.n
        """).fetchall()
    keys = {}
    for table, column in rows:
        keys.setdefault(table, []).append(column)
    return keys


def columns(conninfo, table):
    """A table's columns and their types, as Postgres names them."""
    with psycopg.connect(conninfo) as conn:
        rows = conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s",
            (table,),
        ).fetchall()
    return dict(rows)


def test_each_table_is_keyed_by_the_request_the_observation_or_the_feed(database):
    assert primary_keys(database) == {
        "alembic_version": ["version_num"],
        "gtfs_agency": ["feed_id", "agency_id"],
        "gtfs_calendar": ["feed_id", "service_id"],
        "gtfs_calendar_dates": ["feed_id", "service_id", "date"],
        "gtfs_feed": ["feed_id"],
        "gtfs_frequencies": ["feed_id", "trip_id", "start_time"],
        "gtfs_routes": ["feed_id", "route_id"],
        "gtfs_shapes": ["feed_id", "shape_id", "shape_pt_sequence"],
        "gtfs_stop_times": ["feed_id", "trip_id", "stop_sequence"],
        "gtfs_stops": ["feed_id", "stop_id"],
        "gtfs_transfers": ["feed_id", "from_stop_id", "to_stop_id"],
        "gtfs_trips": ["feed_id", "trip_id"],
        "positions": ["vid", "tmstmp"],
        "raw_body": ["poll_id", "request_number"],
        "request_log": ["poll_id", "request_number"],
    }


def test_a_position_has_a_column_for_every_vehicle_field(database):
    fields = {f.name for f in dataclasses.fields(Vehicle)}
    assert fields - columns(database, "positions").keys() == set()


def test_times_are_naive_utc_and_poll_id_is_a_uuid(database):
    log = columns(database, "request_log")
    position = columns(database, "positions")
    assert (log["poll_id"], log["params"], log["request_end_time"]) == ("uuid", "jsonb", "timestamp without time zone")
    assert (position["tmstmp"], position["srvtmstmp"]) == ("timestamp without time zone",) * 2


def test_raw_bodies_are_compressed_with_lz4(database):
    with psycopg.connect(database) as conn:
        compression = conn.execute(
            "SELECT attcompression FROM pg_attribute WHERE attrelid = 'raw_body'::regclass AND attname = 'body'"
        ).fetchone()
    assert compression == ("l",)


@pytest.mark.parametrize("table", ["raw_body", "position"])
def test_a_row_must_reference_a_logged_request(database, table):
    poll_id = "00000000-0000-5000-8000-000000000000"
    insert = {
        "raw_body": "INSERT INTO raw_body (poll_id, request_number, body) VALUES (%s, 1, 'x')",
        "position": """
            INSERT INTO positions (vid, tmstmp, lat, lon, hdg, pid, rt, des, pdist, dly, tatripid, tablockid,
                                  origtatripno, mode, poll_id, request_number)
            VALUES ('8123', '2026-11-20 14:15:30', 41.88, -87.63, 358, 5432, '22', 'Howard', 12400, false,
                    '1001', '22 -701', '260001', 1, %s, 1)
        """,
    }[table]
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(insert, (poll_id,))


# The columns of each .txt file in CTA's feed, as fetched 2026-11-29.
GTFS_FILES = {
    "agency": "agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone,agency_fare_url",
    "calendar": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date",
    "calendar_dates": "service_id,date,exception_type",
    "frequencies": "trip_id,start_time,end_time,headway_secs",
    "routes": "agency_id,route_id,route_short_name,route_long_name,route_type,route_url,route_color,route_text_color",
    "shapes": "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled",
    "stop_times": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,pickup_type,"
    "shape_dist_traveled",
    "stops": "stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,location_type,parent_station,wheelchair_boarding",
    "transfers": "from_stop_id,to_stop_id,transfer_type",
    "trips": "route_id,service_id,trip_id,direction_id,block_id,shape_id,direction,wheelchair_accessible,schd_trip_id",
}


@pytest.mark.parametrize("name", GTFS_FILES)
def test_each_gtfs_file_has_a_table_with_its_columns_and_the_feed_id(database, name):
    assert columns(database, f"gtfs_{name}").keys() == {"feed_id", *GTFS_FILES[name].split(",")}


def test_a_feed_keeps_its_two_times_and_the_service_dates_it_covers(database):
    assert columns(database, "gtfs_feed") == {
        "feed_id": "text",
        "published_at": "timestamp without time zone",
        "fetched_at": "timestamp without time zone",
        "first_service_date": "date",
        "last_service_date": "date",
        "loaded_at": "timestamp without time zone",
    }


def test_stop_times_are_integer_seconds_and_service_dates_are_dates(database):
    stop_times = columns(database, "gtfs_stop_times")
    calendar = columns(database, "gtfs_calendar")
    assert (stop_times["arrival_time"], stop_times["departure_time"]) == ("integer", "integer")
    assert (calendar["start_date"], columns(database, "gtfs_calendar_dates")["date"]) == ("date", "date")


@pytest.mark.parametrize("name", GTFS_FILES)
def test_a_gtfs_row_must_belong_to_a_loaded_feed(database, name):
    with psycopg.connect(database) as conn:
        references = conn.execute(
            """
            SELECT confrelid::regclass::text FROM pg_constraint
            WHERE contype = 'f' AND conrelid = %s::regclass
            """,
            (f"gtfs_{name}",),
        ).fetchall()
    assert references == [("gtfs_feed",)]


def test_the_cli_migrates_the_database_in_database_url(postgres, monkeypatch):
    # As the migrate service runs it: `alembic upgrade head` in the repo, DATABASE_URL as psycopg writes it.
    conninfo = postgres.get_connection_url(driver=None)
    monkeypatch.setenv("DATABASE_URL", conninfo)
    monkeypatch.chdir(REPO)

    alembic_cli(argv=["upgrade", "head"])
    try:
        assert "positions" in primary_keys(conninfo)
    finally:
        alembic_cli(argv=["downgrade", "base"])
