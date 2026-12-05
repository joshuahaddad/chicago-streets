"""The GTFS load: a feed's ID, the conversions from CTA's text, and one transaction per feed (note 0003)."""

import zipfile
from datetime import date, datetime

import psycopg
import pytest
from conftest import GTFS_FILES, gtfs_zip

from chicago_streets.ingest.gtfs.errors import GtfsFeedError
from chicago_streets.ingest.gtfs.load import LoadResult, feed_id, load_feed, parse_date, parse_time

PUBLISHED_AT = datetime(2026, 11, 10, 15, 0, 0)
FETCHED_AT = datetime(2026, 11, 11, 9, 0, 0)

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
)


def row_counts(conn):
    """Rows per feed in every GTFS table, and the feeds in gtfs_feed."""
    counts = {
        table: dict(conn.execute(f"SELECT feed_id, count(*) FROM {table} GROUP BY 1").fetchall())  # noqa: S608
        for table in GTFS_TABLES
    }
    counts["gtfs_feed"] = sorted(row[0] for row in conn.execute("SELECT feed_id FROM gtfs_feed"))
    return counts


def load(conn, path):
    return load_feed(conn, path, published_at=PUBLISHED_AT, fetched_at=FETCHED_AT)


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


def test_a_feed_id_is_the_same_for_the_same_files_zipped_again(tmp_path):
    reordered = dict(reversed(GTFS_FILES.items()))
    first = gtfs_zip(tmp_path / "a.zip")
    second = gtfs_zip(tmp_path / "b.zip", reordered)
    with zipfile.ZipFile(first) as a, zipfile.ZipFile(second) as b:
        assert feed_id(a) == feed_id(b)


def test_a_feed_id_changes_with_a_files_bytes_or_its_name(tmp_path):
    renamed = {("licence.htm" if k.endswith(".htm") else k): v for k, v in GTFS_FILES.items()}
    paths = [
        gtfs_zip(tmp_path / "base.zip"),
        gtfs_zip(tmp_path / "edited.zip", stops_txt=GTFS_FILES["stops.txt"].replace("Example", "Other")),
        gtfs_zip(tmp_path / "renamed.zip", renamed),
    ]
    ids = set()
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            ids.add(feed_id(archive))
    assert len(ids) == 3


def test_a_feed_id_is_sha256_hex(tmp_path):
    with zipfile.ZipFile(gtfs_zip(tmp_path / "a.zip")) as archive:
        assert len(feed_id(archive)) == 64


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("08:15:00", 29700), ("8:15:00", 29700), ("25:30:00", 91800), ("", None)],
)
def test_a_stop_time_is_seconds_from_the_start_of_the_service_day(text, seconds):
    assert parse_time(text) == seconds


def test_a_service_date_is_read_from_yyyymmdd():
    assert (parse_date("20261029"), parse_date("")) == (date(2026, 10, 29), None)


def test_a_loaded_feed_has_its_rows_converted(conn, tmp_path):
    result = load(conn, gtfs_zip(tmp_path / "a.zip"))
    assert result.loaded
    rows = conn.execute(
        "SELECT trip_id, arrival_time, stop_headsign FROM gtfs_stop_times WHERE feed_id = %s ORDER BY 1, 2",
        (result.feed_id,),
    ).fetchall()
    assert rows == [
        ("6820000001", 29700, "Howard"),
        ("6820000001", 30090, "Howard"),
        ("6820000002", 91200, None),
        ("6820000002", 91800, None),
    ]


def test_a_feed_records_its_times_and_the_service_dates_it_covers(conn, tmp_path):
    result = load(conn, gtfs_zip(tmp_path / "a.zip"))
    row = conn.execute(
        "SELECT published_at, fetched_at, first_service_date, last_service_date FROM gtfs_feed WHERE feed_id = %s",
        (result.feed_id,),
    ).fetchone()
    # calendar runs 29 Oct to 31 Dec; calendar_dates removes 26 Nov and adds 2 Jan.
    assert row == (PUBLISHED_AT, FETCHED_AT, date(2026, 10, 29), date(2027, 1, 2))


def test_two_feed_versions_sit_side_by_side(conn, tmp_path):
    first = load(conn, gtfs_zip(tmp_path / "a.zip"))
    second = load(conn, gtfs_zip(tmp_path / "b.zip", stops_txt=GTFS_FILES["stops.txt"].replace("Example", "Other")))
    counts = row_counts(conn)
    assert counts["gtfs_feed"] == sorted([first.feed_id, second.feed_id])
    assert counts["gtfs_stop_times"] == {first.feed_id: 4, second.feed_id: 4}
    names = conn.execute("SELECT feed_id, stop_name FROM gtfs_stops WHERE stop_id = '1001'").fetchall()
    assert sorted(names) == sorted([(first.feed_id, "Clark & Example"), (second.feed_id, "Clark & Other")])


def test_the_same_feed_loaded_twice_adds_nothing(conn, tmp_path):
    first = load(conn, gtfs_zip(tmp_path / "a.zip"))
    before = row_counts(conn)
    again = load(conn, gtfs_zip(tmp_path / "again.zip", dict(reversed(GTFS_FILES.items()))))
    assert again == LoadResult(feed_id=first.feed_id, loaded=False)
    assert row_counts(conn) == before


def test_a_load_that_dies_halfway_leaves_nothing_and_can_run_again(conn, tmp_path):
    empty = row_counts(conn)
    # stop_times loads after calendar, routes, shapes and others; its last row is bad.
    broken = GTFS_FILES["stop_times.txt"] + "6820000002,26:xx:00,26:00:00,1003,3,,0,7000\n"
    with pytest.raises(GtfsFeedError, match="stop_times.txt line 6: arrival_time"):
        load(conn, gtfs_zip(tmp_path / "broken.zip", stop_times_txt=broken))
    assert row_counts(conn) == empty
    assert load(conn, gtfs_zip(tmp_path / "a.zip")).loaded


def test_a_file_whose_columns_differ_is_refused(conn, tmp_path):
    changed = GTFS_FILES["routes.txt"].replace("route_text_color", "route_sort_order")
    with pytest.raises(GtfsFeedError, match="routes.txt: columns"):
        load(conn, gtfs_zip(tmp_path / "a.zip", routes_txt=changed))
    assert row_counts(conn)["gtfs_feed"] == []


def test_a_txt_file_with_no_table_is_refused(conn, tmp_path):
    with pytest.raises(GtfsFeedError, match="feed_info.txt: no table"):
        load(conn, gtfs_zip(tmp_path / "a.zip", feed_info_txt="feed_publisher_name\nCTA\n"))


def test_a_feed_with_no_service_dates_is_refused(conn, tmp_path):
    with pytest.raises(GtfsFeedError, match="calendar.txt: the feed covers no service dates"):
        load(
            conn,
            gtfs_zip(
                tmp_path / "a.zip",
                calendar_txt=GTFS_FILES["calendar.txt"].splitlines()[0] + "\n",
                calendar_dates_txt="service_id,date,exception_type\n",
            ),
        )


def test_a_row_with_too_few_values_is_refused(conn, tmp_path):
    short = GTFS_FILES["transfers.txt"] + "1002,1001\n"
    with pytest.raises(GtfsFeedError, match="transfers.txt line 3: 2 values for 3 columns"):
        load(conn, gtfs_zip(tmp_path / "a.zip", transfers_txt=short))
