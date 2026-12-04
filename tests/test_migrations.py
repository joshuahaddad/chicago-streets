"""The schema the migrations in migrations/versions build: design note 0004's request log, raw bodies and positions."""

import dataclasses

import psycopg
import pytest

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


def test_each_table_is_keyed_by_the_request_or_the_observation(database):
    assert primary_keys(database) == {
        "alembic_version": ["version_num"],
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
