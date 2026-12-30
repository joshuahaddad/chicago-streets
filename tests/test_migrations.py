"""The schema the migrations in migrations/versions build.

The request log, raw bodies and positions, the GTFS feeds, the pattern versions, the arrivals, and the departures as
they became known.
"""

import dataclasses

import psycopg
import pytest
from alembic import command
from alembic.config import Config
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


def test_each_table_is_keyed_by_the_request_the_observation_the_feed_or_the_version(database):
    assert primary_keys(database) == {
        "alembic_version": ["version_num"],
        "departure_seen": ["stsd", "vid", "stst", "stpid", "visit", "known_at"],
        "route_speed": ["stsd", "rt", "known_at"],
        "run_trip": ["stsd", "rt", "stst", "pid", "feed_id"],
        "gtfs_agency": ["feed_id", "agency_id"],
        "gtfs_calendar": ["feed_id", "service_id"],
        "gtfs_calendar_dates": ["feed_id", "service_id", "date"],
        "gtfs_feed": ["feed_id"],
        "gtfs_feed_refused": ["feed_id", "fetched_at"],
        "gtfs_frequencies": ["feed_id", "trip_id", "start_time"],
        "gtfs_routes": ["feed_id", "route_id"],
        "gtfs_shapes": ["feed_id", "shape_id", "shape_pt_sequence"],
        "gtfs_stop_times": ["feed_id", "trip_id", "stop_sequence"],
        "gtfs_stops": ["feed_id", "stop_id"],
        "gtfs_transfers": ["feed_id", "from_stop_id", "to_stop_id"],
        "gtfs_trips": ["feed_id", "trip_id"],
        "pattern_point": ["pid", "first_seen", "seq"],
        "pattern_version": ["pid", "first_seen"],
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


def insert_version(conn, first_seen, last_seen, pid=5432):
    conn.execute(
        """
        INSERT INTO pattern_version (pid, first_seen, last_seen, content_hash, rtdir, dtrid, ln)
        VALUES (%s, %s, %s, repeat('a', 64), 'Northbound', NULL, 3650.0)
        """,
        (pid, first_seen, last_seen),
    )


def test_a_pattern_version_keeps_its_times_hash_direction_detour_and_length(database):
    assert columns(database, "pattern_version") == {
        "pid": "integer",
        "first_seen": "timestamp without time zone",
        "last_seen": "timestamp without time zone",
        "content_hash": "text",
        "rtdir": "text",
        "dtrid": "text",
        "ln": "double precision",
        "inserted_at": "timestamp without time zone",
    }


def test_a_stored_pattern_version_gets_the_time_its_request_was_stored(postgres, database):
    config = Config(toml_file=str(REPO / "pyproject.toml"))
    config.set_main_option("sqlalchemy.url", postgres.get_connection_url())
    command.downgrade(config, "d8f1b6c3a940")
    # By when it was sent and stored: one before the versions, a failed one, one for another pid, then the two that
    # stored a version each, with a repeat between them.
    requests = [
        ("2026-12-05 07:00:00", "2026-12-05 07:00:01", "5432", None),
        ("2026-12-05 13:00:00", "2026-12-05 13:00:01", "5432", "Transient"),
        ("2026-12-05 13:30:00", "2026-12-05 13:30:01", "54321", None),
        ("2026-12-05 14:00:00", "2026-12-05 14:00:02", "17,5432", None),
        ("2026-12-05 15:00:00", "2026-12-05 15:00:02", "5432,17", None),
        ("2026-12-05 16:00:00", "2026-12-05 16:00:03", "5432", None),
    ]
    with psycopg.connect(database) as conn:
        for number, (sent, stored, pids, error) in enumerate(requests):
            conn.execute(
                """
                INSERT INTO request_log (poll_id, request_number, call, params, error, request_start_time,
                                         request_end_time, inserted_at)
                VALUES (gen_random_uuid(), %s, 'getpatterns', jsonb_build_object('pid', %s::text), %s, %s, %s, %s)
                """,
                (number, pids, error, sent, stored, stored),
            )
        insert_version(conn, "2026-12-05 08:00:00", "2026-12-05 15:00:00")  # Backdated.
        insert_version(conn, "2026-12-05 16:00:00", "2026-12-05 16:00:00")

    command.upgrade(config, "head")

    with psycopg.connect(database) as conn:
        times = conn.execute("SELECT inserted_at::text FROM pattern_version ORDER BY first_seen").fetchall()
    assert times == [("2026-12-05 14:00:02",), ("2026-12-05 16:00:03",)]


def test_a_pattern_point_has_the_fields_of_a_point(database):
    assert columns(database, "pattern_point").keys() == {
        "pid",
        "first_seen",
        "seq",
        "typ",
        "stpid",
        "stpnm",
        "lat",
        "lon",
        "pdist",
    }


@pytest.mark.parametrize(
    ("first_seen", "last_seen"),
    [
        ("2026-12-05 12:00:00", "2026-12-05 13:00:00"),  # Inside the stored version.
        ("2026-12-05 09:00:00", "2026-12-05 10:00:00"),  # Ends where the stored version starts.
        ("2026-12-05 11:00:00", "2026-12-05 10:00:00"),  # Ends before it starts.
    ],
)
def test_a_pids_versions_cannot_overlap_or_run_backwards(database, first_seen, last_seen):
    with psycopg.connect(database) as conn:
        insert_version(conn, "2026-12-05 10:00:00", "2026-12-05 14:00:00")
        with pytest.raises(psycopg.errors.IntegrityError):
            insert_version(conn, first_seen, last_seen)


def test_another_pids_version_may_cover_the_same_time(database):
    with psycopg.connect(database) as conn:
        insert_version(conn, "2026-12-05 10:00:00", "2026-12-05 14:00:00")
        insert_version(conn, "2026-12-05 10:00:00", "2026-12-05 14:00:00", pid=5433)


@pytest.mark.parametrize(
    ("typ", "stpid", "pdist", "allowed"),
    [("S", "1001", 0.0, True), ("W", None, None, True), ("S", "1001", None, False), ("W", None, 0.0, False)],
)
def test_a_stop_has_a_stop_id_and_pdist_and_a_waypoint_has_neither(database, typ, stpid, pdist, allowed):
    insert = """
        INSERT INTO pattern_point (pid, first_seen, seq, typ, stpid, stpnm, lat, lon, pdist)
        VALUES (5432, '2026-12-05 10:00:00', 1, %s, %s, %s, 41.88, -87.63, %s)
    """
    with psycopg.connect(database) as conn:
        insert_version(conn, "2026-12-05 10:00:00", "2026-12-05 14:00:00")
        if allowed:
            conn.execute(insert, (typ, stpid, stpid and "Clark & Example", pdist))
        else:
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(insert, (typ, stpid, stpid and "Clark & Example", pdist))


def test_a_point_must_belong_to_a_stored_version(database):
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("""
            INSERT INTO pattern_point (pid, first_seen, seq, typ, lat, lon)
            VALUES (5432, '2026-12-05 10:00:00', 1, 'W', 41.88, -87.63)
        """)


def test_position_version_is_a_plain_view_with_every_position_column(database):
    with psycopg.connect(database) as conn:
        kinds = conn.execute(
            "SELECT relname, relkind FROM pg_class WHERE relname IN ('position_version', 'pattern_version')"
        ).fetchall()
    assert dict(kinds) == {"position_version": "v", "pattern_version": "r"}
    view = columns(database, "position_version")
    assert view.keys() == {*columns(database, "positions"), "version_first_seen"}
    assert view["version_first_seen"] == "timestamp without time zone"


def test_a_departure_seen_must_name_a_stored_stop(database):
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("""
            INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at, pid, version_first_seen, seq,
                                        departed_at, bracket_s, pattern_backfilled)
            VALUES ('2026-12-10', '8123', 29700, '1001', 1, '2026-12-10 14:01', 5432, '2026-12-05 10:00', 1,
                    '2026-12-10 14:00', 30, true)
        """)


@pytest.mark.parametrize(
    ("visit", "arrived_at", "bracket_s"),
    [(0, None, 30), (1, None, 0), (1, "2026-12-10 14:01", 30)],
    ids=["visit 0", "bracket 0", "arrival after departure"],
)
def test_a_departure_seen_checks_its_visit_bracket_and_order(database, visit, arrived_at, bracket_s):
    with psycopg.connect(database) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at, pid, version_first_seen, seq,
                                        arrived_at, departed_at, bracket_s, pattern_backfilled)
            VALUES ('2026-12-10', '8123', 29700, '1001', %s, '2026-12-10 14:01', 5432, '2026-12-05 10:00', 1, %s,
                    '2026-12-10 14:00', %s, true)
            """,
            (visit, arrived_at, bracket_s),
        )


def test_a_departure_seen_keeps_the_arrival_s_columns_and_when_it_became_known(database):
    assert columns(database, "departure_seen") == {
        "stsd": "date",
        "vid": "text",
        "stst": "integer",
        "stpid": "text",
        "visit": "smallint",
        "known_at": "timestamp without time zone",
        "pid": "integer",
        "version_first_seen": "timestamp without time zone",
        "seq": "integer",
        "arrived_at": "timestamp without time zone",
        "departed_at": "timestamp without time zone",
        "bracket_s": "double precision",
        "pattern_gap_s": "double precision",
        "pattern_backfilled": "boolean",
    }


@pytest.mark.parametrize(
    ("columns_set", "values"),
    [("arrived_at", "'2026-12-10 14:00'"), ("pattern_gap_s", "60"), ("bracket_s, pattern_backfilled", "30, true")],
    ids=["an arrival", "a pattern gap", "some of a departure"],
)
def test_a_withdrawn_departure_holds_no_value(database, columns_set, values):
    with psycopg.connect(database) as conn:
        conn.execute(
            "INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at) "
            "VALUES ('2026-12-10', '8123', 29700, '1001', 1, '2026-12-10 14:00')"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                f"INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at, {columns_set}) "  # noqa: S608
                f"VALUES ('2026-12-10', '8123', 29700, '1001', 1, '2026-12-10 14:05', {values})"
            )


def test_arrivals_is_not_dropped_while_it_holds_a_day_departure_seen_lacks(postgres, database):
    config = Config(toml_file=str(REPO / "pyproject.toml"))
    config.set_main_option("sqlalchemy.url", postgres.get_connection_url())
    command.downgrade(config, "507d1063d3d4")
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("SET session_replication_role = replica")  # The row's stop isn't stored.
        for day in ("2026-12-10", "2026-12-11"):
            conn.execute(
                "INSERT INTO arrivals VALUES (%s, '8123', 29700, '1001', 1, 5432, '2026-12-05 10:00', 1, NULL, "
                "'2026-12-10 14:00', 30, NULL, true)",
                (day,),
            )
        conn.execute(
            "INSERT INTO departure_seen (stsd, vid, stst, stpid, visit, known_at) "
            "VALUES ('2026-12-10', '8123', 29700, '1001', 1, '2026-12-10 14:01')"
        )

        with pytest.raises(Exception, match="departure_seen does not: 2026-12-11. Build them first"):
            command.upgrade(config, "head")
        assert conn.execute("SELECT count(*) FROM arrivals").fetchone() == (2,)

        conn.execute("DELETE FROM arrivals WHERE stsd = '2026-12-11'")
        command.upgrade(config, "head")
        assert conn.execute("SELECT to_regclass('arrivals')").fetchone() == (None,)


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
