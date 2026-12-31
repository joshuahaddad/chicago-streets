"""Live: the picture made from positions, how a failure is shown, and that tabs share one read."""

from datetime import date, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.views import live
from chicago_streets_explorer.views.live import Feed, epoch_ms, picture_of

T0 = datetime(2026, 12, 17, 15)


def row(vid, seconds, **changes):
    tmstmp = T0 + timedelta(seconds=seconds)
    place = {"lat": 41.880001234, "lon": -87.630001234, "hdg": 90, "pid": 1, "rt": "9", "des": "North", "dly": False}
    run = {"pdist": seconds * 10, "stsd": date(2026, 12, 17), "stst": 32_400}
    return {"vid": vid, "tmstmp": tmstmp, "inserted_at": tmstmp + timedelta(seconds=8)} | place | run | changes


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_a_bus_is_its_newest_ping_with_its_trail_oldest_first():
    found = picture_of([row("7", 0), row("7", 30), row("8", 20, stsd=None, stst=None)])

    seven, eight = found["buses"]
    assert (seven["tmstmp"], seven["pdist"], seven["stsd"]) == (epoch_ms(T0) + 30_000, 300, "2026-12-17")
    assert seven["trail"] == [[-87.63, 41.88, epoch_ms(T0) + s * 1000, s * 10, 1] for s in (0, 30)]
    assert (eight["stsd"], eight["stst"]) == (None, None)
    assert (found["newest_ping"], found["newest_stored"]) == (epoch_ms(T0) + 30_000, epoch_ms(T0) + 38_000)
    assert picture_of([]) == {"newest_ping": None, "newest_stored": None, "buses": []}


def test_tabs_that_ask_together_share_one_read():
    reads = []
    clock = Clock()
    feed = Feed(lambda: reads.append(1) or [row("7", 0)], timeout_s=5, clock=clock)

    feed.look()
    clock.now += live.REUSE_S - 1
    feed.look()
    assert len(reads) == 1
    clock.now += 1
    assert feed.look()["read_at"] == 1_005_000
    assert len(reads) == 2


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (psycopg.OperationalError("connection to 10.1.2.3 as someone failed"), "The database can’t be reached"),
        (psycopg.errors.QueryCanceled("canceling statement"), "The database took over 7 s to answer"),
    ],
)
def test_a_failed_read_keeps_the_last_picture_and_never_repeats_the_databases_words(error, says):
    answers = [[row("7", 0)], error]
    clock = Clock()

    def read():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    feed = Feed(read, timeout_s=7, clock=clock)
    first = feed.look()
    clock.now += 60
    second = feed.look()

    assert first["error"] is None
    assert second == {"now": 1_060_000, "read_at": 1_000_000, "error": says, "picture": first["picture"]}


def test_without_a_database_the_view_is_told_so(tmp_path):
    client = TestClient(create_app(Settings(data_dir=tmp_path), web=tmp_path))

    found = client.get("/api/live/buses").json()

    assert (found["picture"], found["error"]) == (None, "This explorer has no database set")
