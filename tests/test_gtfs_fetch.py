"""The daily fetch: a conditional GET for CTA's feed, the zip kept by feed ID, then the load (note 0003)."""

import logging
import zipfile
from datetime import datetime

import httpx
import psycopg
import pytest
from conftest import GTFS_FILES, gtfs_zip

from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.gtfs import fetch
from chicago_streets.ingest.gtfs.errors import GtfsFeedError, GtfsFeedRefused, GtfsFetchError
from chicago_streets.ingest.gtfs.fetch import FEED_URL, Settings, fetch_and_load, main, read_settings
from chicago_streets.ingest.gtfs.load import feed_id, load_feed

NOW = datetime(2026, 12, 4, 9, 0, 0)
LAST_MODIFIED = "Tue, 10 Nov 2026 15:00:00 GMT"


class FakeCTA:
    """A transport that answers the feed URL as CTA does, and records the requests it got."""

    def __init__(self, response):
        self.response = response
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        assert str(request.url) == FEED_URL
        return self.response


def serve(response):
    cta = FakeCTA(response)
    return cta, httpx.Client(transport=httpx.MockTransport(cta))


def zip_response(path, **headers):
    return httpx.Response(200, content=path.read_bytes(), headers={"Last-Modified": LAST_MODIFIED, **headers})


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        yield connection


@pytest.fixture
def archive(tmp_path):
    directory = tmp_path / "archive"
    directory.mkdir()
    return directory


def test_a_new_feed_is_kept_by_its_id_and_loaded(conn, archive, tmp_path):
    cta, client = serve(zip_response(gtfs_zip(tmp_path / "cta.zip")))
    result = fetch_and_load(conn, client, archive_dir=archive, now=NOW)
    with zipfile.ZipFile(tmp_path / "cta.zip") as sent:
        expected = feed_id(sent)
    assert result is not None and (result.feed_id, result.loaded) == (expected, True)
    assert [p.name for p in archive.iterdir()] == [f"{expected}.zip"]
    row = conn.execute("SELECT published_at, fetched_at FROM gtfs_feed").fetchone()
    assert row == (datetime(2026, 11, 10, 15), NOW)


def test_with_no_feed_loaded_the_get_is_unconditional(conn, archive, tmp_path):
    cta, client = serve(zip_response(gtfs_zip(tmp_path / "cta.zip")))
    fetch_and_load(conn, client, archive_dir=archive, now=NOW)
    assert "if-modified-since" not in cta.requests[0].headers


def test_the_get_asks_for_a_feed_newer_than_the_newest_loaded(conn, archive, tmp_path):
    load_feed(conn, gtfs_zip(tmp_path / "old.zip"), published_at=datetime(2026, 11, 10, 15), fetched_at=NOW)
    cta, client = serve(httpx.Response(304))
    assert fetch_and_load(conn, client, archive_dir=archive, now=NOW) is None
    assert cta.requests[0].headers["if-modified-since"] == LAST_MODIFIED
    assert list(archive.iterdir()) == []


def test_a_reupload_of_the_same_files_is_kept_once_and_not_loaded_again(conn, archive, tmp_path):
    first = gtfs_zip(tmp_path / "first.zip")
    again = gtfs_zip(tmp_path / "again.zip", dict(reversed(GTFS_FILES.items())))
    fetch_and_load(conn, serve(zip_response(first))[1], archive_dir=archive, now=NOW)
    result = fetch_and_load(conn, serve(zip_response(again))[1], archive_dir=archive, now=NOW)
    assert result is not None and not result.loaded
    assert len(list(archive.iterdir())) == 1
    assert conn.execute("SELECT count(*) FROM gtfs_feed").fetchone() == (1,)


def test_a_feed_with_no_last_modified_is_loaded_with_none(conn, archive, tmp_path):
    response = httpx.Response(200, content=gtfs_zip(tmp_path / "cta.zip").read_bytes())
    fetch_and_load(conn, serve(response)[1], archive_dir=archive, now=NOW)
    assert conn.execute("SELECT published_at FROM gtfs_feed").fetchone() == (None,)


def test_a_server_error_raises_and_leaves_no_file(conn, archive):
    with pytest.raises(GtfsFetchError, match="503"):
        fetch_and_load(conn, serve(httpx.Response(503))[1], archive_dir=archive, now=NOW)
    assert list(archive.iterdir()) == []


def test_a_timeout_raises_a_fetch_error(conn, archive):
    def time_out(request):
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(time_out))
    with pytest.raises(GtfsFetchError, match="ReadTimeout"):
        fetch_and_load(conn, client, archive_dir=archive, now=NOW)


def test_a_body_that_isnt_a_zip_is_refused_and_not_kept(conn, archive):
    page = httpx.Response(200, content=b"<html>Maintenance</html>")
    with pytest.raises(GtfsFeedError, match="not a zip"):
        fetch_and_load(conn, serve(page)[1], archive_dir=archive, now=NOW)
    assert list(archive.iterdir()) == []


def test_a_feed_that_fails_to_load_is_still_kept(conn, archive, tmp_path):
    broken = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n")
    with pytest.raises(GtfsFeedError, match="routes.txt: columns"):
        fetch_and_load(conn, serve(zip_response(broken))[1], archive_dir=archive, now=NOW)
    assert len(list(archive.iterdir())) == 1


NEWER = "Thu, 10 Dec 2026 15:00:00 GMT"


def refused_rows(conn):
    return conn.execute("SELECT feed_id, published_at, fetched_at, error FROM gtfs_feed_refused").fetchall()


def test_a_refused_feed_is_recorded_with_ctas_published_at(conn, archive, tmp_path):
    broken = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n")
    with zipfile.ZipFile(broken) as sent:
        expected = feed_id(sent)
    with pytest.raises(GtfsFeedRefused, match="routes.txt: columns") as raised:
        fetch_and_load(conn, serve(zip_response(broken))[1], archive_dir=archive, now=NOW)
    assert (raised.value.feed_id, raised.value.published_at) == (expected, datetime(2026, 11, 10, 15))
    assert refused_rows(conn) == [(expected, datetime(2026, 11, 10, 15), NOW, "GtfsFeedError")]
    assert conn.execute("SELECT count(*) FROM gtfs_feed").fetchone() == (0,)


def test_the_next_fetch_asks_for_a_feed_newer_than_the_refused_one(conn, archive, tmp_path):
    load_feed(conn, gtfs_zip(tmp_path / "old.zip"), published_at=datetime(2026, 10, 1), fetched_at=NOW)
    broken = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n")
    with pytest.raises(GtfsFeedRefused):
        fetch_and_load(conn, serve(zip_response(broken))[1], archive_dir=archive, now=NOW)
    cta, client = serve(httpx.Response(304))
    assert fetch_and_load(conn, client, archive_dir=archive, now=NOW) is None
    assert cta.requests[0].headers["if-modified-since"] == LAST_MODIFIED


def test_a_newer_feed_after_a_refusal_still_loads(conn, archive, tmp_path):
    broken = gtfs_zip(tmp_path / "broken.zip", routes_txt="route_id\n22\n")
    with pytest.raises(GtfsFeedRefused):
        fetch_and_load(conn, serve(zip_response(broken))[1], archive_dir=archive, now=NOW)
    fixed = zip_response(gtfs_zip(tmp_path / "fixed.zip"), **{"Last-Modified": NEWER})
    result = fetch_and_load(conn, serve(fixed)[1], archive_dir=archive, now=NOW)
    assert result is not None and result.loaded
    assert conn.execute("SELECT published_at FROM gtfs_feed").fetchone() == (datetime(2026, 12, 10, 15),)


def test_a_refused_feed_with_no_last_modified_is_recorded_and_fetched_again(conn, archive, tmp_path):
    broken = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n")
    response = httpx.Response(200, content=broken.read_bytes())
    with pytest.raises(GtfsFeedRefused):
        fetch_and_load(conn, serve(response)[1], archive_dir=archive, now=NOW)
    assert [row[1] for row in refused_rows(conn)] == [None]
    cta, client = serve(httpx.Response(304))
    fetch_and_load(conn, client, archive_dir=archive, now=NOW)
    assert "if-modified-since" not in cta.requests[0].headers


def test_a_body_that_isnt_a_zip_records_nothing(conn, archive):
    page = httpx.Response(200, content=b"<html>Maintenance</html>")
    with pytest.raises(GtfsFeedError) as raised:
        fetch_and_load(conn, serve(page)[1], archive_dir=archive, now=NOW)
    assert not isinstance(raised.value, GtfsFeedRefused)
    assert refused_rows(conn) == []


def test_a_fetch_error_records_nothing(conn, archive):
    with pytest.raises(GtfsFetchError):
        fetch_and_load(conn, serve(httpx.Response(503))[1], archive_dir=archive, now=NOW)
    assert refused_rows(conn) == []


def test_a_postgres_failure_records_nothing(conn, archive, tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise psycopg.errors.DiskFull("made up for this test")

    monkeypatch.setattr(fetch, "load_feed", fail)
    with pytest.raises(psycopg.errors.DiskFull):
        fetch_and_load(conn, serve(zip_response(gtfs_zip(tmp_path / "cta.zip")))[1], archive_dir=archive, now=NOW)
    assert refused_rows(conn) == []


def test_settings_come_from_the_environment(tmp_path):
    settings = read_settings({"DATABASE_URL": "postgresql://example", "GTFS_ARCHIVE_DIR": str(tmp_path)})
    assert settings == Settings(database_url="postgresql://example", archive_dir=tmp_path)


@pytest.mark.parametrize("missing", ["DATABASE_URL", "GTFS_ARCHIVE_DIR"])
def test_a_missing_setting_is_named(tmp_path, missing):
    environ = {"DATABASE_URL": "postgresql://example", "GTFS_ARCHIVE_DIR": str(tmp_path)}
    del environ[missing]
    with pytest.raises(ConfigurationError, match=f"{missing}: not set"):
        read_settings(environ)


def test_main_fetches_loads_and_exits_zero(database, archive, tmp_path, monkeypatch, caplog):
    body = gtfs_zip(tmp_path / "cta.zip").read_bytes()
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("GTFS_ARCHIVE_DIR", str(archive))
    monkeypatch.setattr(
        fetch,
        "client",
        lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))),
    )
    with caplog.at_level(logging.INFO):
        assert main() == 0
    assert "loaded" in caplog.text


def test_main_reports_a_failure_and_exits_one(monkeypatch, caplog, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("GTFS_ARCHIVE_DIR", str(tmp_path))
    assert main() == 1
    assert "DATABASE_URL: not set" in caplog.text


def test_main_reports_postgres_by_error_type_never_the_connection_string(monkeypatch, caplog, tmp_path):
    word = "made-up-for-this-test"
    monkeypatch.setenv("DATABASE_URL", f"postgresql://user:{word}@127.0.0.1:1/db?connect_timeout=1")
    monkeypatch.setenv("GTFS_ARCHIVE_DIR", str(tmp_path))
    assert main() == 1
    assert "Postgres failed: OperationalError" in caplog.text
    assert word not in caplog.text


@pytest.mark.parametrize(
    ("headers", "expected"),
    [({"Last-Modified": LAST_MODIFIED}, "skipped until CTA publishes a newer feed"), ({}, "fetched again tomorrow")],
)
def test_main_reports_a_refused_feed_and_exits_one(database, archive, tmp_path, monkeypatch, caplog, headers, expected):
    body = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n").read_bytes()
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("GTFS_ARCHIVE_DIR", str(archive))
    monkeypatch.setattr(
        fetch,
        "client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body, headers=headers))
        ),
    )
    assert main() == 1
    assert "refused feed" in caplog.text and expected in caplog.text


def test_the_client_follows_redirects_and_times_out():
    with fetch.client() as http:
        assert (http.follow_redirects, http.timeout.read) == (True, fetch.TIMEOUT)
