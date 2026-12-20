"""Tests for chicago_streets.features: point-in-time features (note 0007).

Every pattern, ping and feed here is made up. The day is Friday 20 November 2026, CST (UTC-6). Route 22's trip
6820000001 in conftest's feed starts at stop 1001 at 08:15 (14:15 UTC) and leaves stop 1002 at 08:21:30.
"""

import uuid
from datetime import date, datetime, timedelta

import psycopg
import pyarrow.parquet as pq
import pytest
from conftest import GTFS_FILES, gtfs_zip

from chicago_streets.errors import ConfigurationError
from chicago_streets.features.bus import (
    MAX_PING_AGE,
    KnownPing,
    TripSchedule,
    bus_ahead,
    bus_features,
    recent_speed,
    run_state,
)
from chicago_streets.features.day import (
    GRID,
    build_rows,
    day_path,
    grid_after,
    load_day,
    main,
    open_store,
    to_table,
    write_day,
)
from chicago_streets.features.training import HORIZON, expand, read_arrivals, read_stops, training_set
from chicago_streets.ingest.gtfs.load import load_feed
from chicago_streets.ingest.gtfs.schedule import feed_in_force, feeds_covering, in_force
from chicago_streets.labels.arrivals import Ping, Stop, rebuild_day

DAY = date(2026, 11, 20)
V1 = datetime(2026, 11, 20, 10)  # The pattern's first version, first seen before any ping.
STST = 29700  # 08:15 local.
PID = 5432  # conftest's shape 68205432 ends in it.
# (stpid, pdist): 1001 and 1002 are in conftest's feed, 1003 is not.
STOPS = (("1001", 0.0), ("1002", 3650.0), ("1003", 20000.0))
HOME = (41.88, -87.63)


def stops(points=STOPS):
    return tuple(
        Stop(seq=n + 1, stpid=stpid, pdist=pdist, lat=HOME[0], lon=HOME[1]) for n, (stpid, pdist) in enumerate(points)
    )


def utc(hms):
    return datetime.combine(DAY, datetime.strptime(hms, "%H:%M:%S").time())


def known(hms, pdist, *, lag=10, inserted=None, version=V1, pid=PID):
    """A ping at `hms` UTC, committed `lag` seconds later (or at `inserted`)."""
    at = utc(hms)
    ping = Ping(tmstmp=at, pid=pid, version=version, pdist=pdist, lat=HOME[0], lon=HOME[1])
    return KnownPing(ping=ping, inserted_at=utc(inserted) if inserted else at + timedelta(seconds=lag))


def every_30_s(start, first_pdist, step, count, **kwargs):
    """`count` pings 30 s apart from `start`, `step` feet apart from `first_pdist`."""
    first = utc(start)
    return [
        known((first + timedelta(seconds=30 * n)).strftime("%H:%M:%S"), first_pdist + step * n, **kwargs)
        for n in range(count)
    ]


# A run that waits at stop 1001 to 14:15:00, then goes 400 ft every 30 s: past 1002 just before 14:19:34.
OWN = every_30_s("14:13:00", 0, 0, 5) + every_30_s("14:15:30", 400, 400, 40)
PATTERNS = {(PID, V1): stops()}


# The per-bus functions


def test_run_state_reads_only_pings_committed_by_t():
    late = known("14:16:00", 800, inserted="14:40:00")
    pings = [p for p in OWN if p.ping.tmstmp != late.ping.tmstmp] + [late]
    pings.sort(key=lambda p: p.ping.tmstmp)

    state = run_state("8123", pings, PATTERNS, utc("14:16:30"))

    # The 14:16:00 ping isn't known until 14:40, so the newest known is 14:15:30's.
    assert state.latest.tmstmp == utc("14:15:30")
    assert state.known_at <= utc("14:16:30")


def test_run_state_is_none_once_the_newest_ping_is_older_than_ten_minutes():
    last = OWN[-1].ping.tmstmp

    assert run_state("8123", OWN, PATTERNS, last + MAX_PING_AGE) is not None
    assert run_state("8123", OWN, PATTERNS, last + MAX_PING_AGE + timedelta(seconds=1)) is None


def test_recent_speed_is_over_the_last_two_minutes_on_one_pattern_version():
    kept = [p.ping for p in OWN[:15]]

    assert recent_speed(kept) == pytest.approx(400 / 30)
    assert recent_speed(kept[:1]) is None


def test_the_bus_ahead_is_the_nearest_ahead_on_the_same_pattern_version():
    t = utc("14:20:00")
    own = run_state("own", OWN, PATTERNS, t)
    near = run_state("near", every_30_s("14:10:00", 4000, 400, 20), PATTERNS, t)
    far = run_state("far", every_30_s("14:05:00", 9000, 400, 30), PATTERNS, t)
    behind = run_state("behind", every_30_s("14:18:00", 0, 100, 4), PATTERNS, t)
    other = {(PID, datetime(2026, 11, 20, 11)): stops()}
    elsewhere = run_state("v2", every_30_s("14:10:00", 4000, 300, 20, version=datetime(2026, 11, 20, 11)), other, t)

    assert bus_ahead(own, [far, behind, near, elsewhere]).vid == "near"
    assert bus_ahead(far, [own, near]) is None


def test_bus_features_measure_against_the_schedule_and_the_bus_ahead():
    t = utc("14:24:00")
    own = run_state("own", OWN, PATTERNS, t)
    ahead = run_state("ahead", every_30_s("14:10:00", 0, 400, 28), PATTERNS, t)
    schedule = TripSchedule(
        feed_id="f",
        fetched_at=datetime(2026, 11, 19),
        departures={("1001", 1): utc("14:15:00"), ("1002", 1): utc("14:21:30")},
    )

    row = bus_features(stsd=DAY, stst=STST, rt="22", t=t, own=own, ahead=ahead, stops=stops(), schedule=schedule)

    departed_1002 = own.events[-1].departed_at
    assert (row.last_departed_seq, row.next_seq) == (2, 3)
    assert row.schedule_deviation_s == pytest.approx((departed_1002 - utc("14:21:30")).total_seconds())
    assert row.ping_age_s == 30.0  # The 14:24:00 ping is committed at 14:24:10, after t.
    assert row.ahead_vid == "ahead"
    # The bus ahead left 1001 and 1002 and hasn't reached 1003, our next stop.
    assert [d.seq for d in row.ahead_departures] == [1, 2]
    assert row.ahead_since_next_stop_s is None
    assert (row.minute_of_day, row.day_of_week) == (8 * 60 + 24, 4)  # 08:24 on a Friday, Chicago time.
    assert row.inputs_known_at == max(own.known_at, ahead.known_at, schedule.fetched_at)
    assert row.inputs_known_at <= t


def test_the_grid_falls_on_whole_two_minutes():
    assert grid_after(utc("14:13:10")) == utc("14:14:00")
    assert grid_after(utc("14:14:00")) == utc("14:14:00")
    assert timedelta(minutes=2) == GRID


# A service day from Postgres


def insert_pattern(conn, pid, first_seen, points=STOPS):
    conn.execute(
        "INSERT INTO pattern_version VALUES (%s, %s, %s, %s, 'Northbound', NULL, %s)",
        (pid, first_seen, first_seen + timedelta(days=30), "0" * 64, points[-1][1]),
    )
    for n, (stpid, pdist) in enumerate(points):
        conn.execute(
            "INSERT INTO pattern_point VALUES (%s, %s, %s, 'S', %s, %s, %s, %s, %s)",
            (pid, first_seen, n + 1, stpid, f"Stop {stpid}", HOME[0], HOME[1], pdist),
        )


def insert_pings(conn, vid, stst, pings, *, rt="22"):
    poll = uuid.uuid4()
    conn.execute(
        "INSERT INTO request_log (poll_id, request_number, call, params, request_start_time, request_end_time) "
        "VALUES (%s, 1, 'getvehicles', '{}', %s, %s)",
        (poll, DAY, DAY),
    )
    for p in pings:
        conn.execute(
            """INSERT INTO positions (vid, tmstmp, lat, lon, hdg, pid, rt, des, pdist, dly, tatripid, tablockid,
                                      origtatripno, mode, stst, stsd, poll_id, request_number, inserted_at)
               VALUES (%s, %s, %s, %s, 0, %s, %s, 'Howard', %s, false, '1', '22 -701', '1', 1, %s, %s, %s, 1, %s)""",
            (vid, p.ping.tmstmp, p.ping.lat, p.ping.lon, p.ping.pid, rt, int(p.ping.pdist), stst, DAY, poll,
             p.inserted_at),
        )  # fmt: skip


# Feed B changes stop 1002's departure to 08:20:00 (14:20 UTC), fetched at 14:30 UTC on the day.
FEED_B_STOP_TIMES = GTFS_FILES["stop_times.txt"].replace("6820000001,08:21:30,08:21:30", "6820000001,08:20:00,08:20:00")
FEED_A_FETCHED = datetime(2026, 11, 19, 10)
FEED_B_FETCHED = utc("14:30:00")


@pytest.fixture
def day(database, tmp_path):
    """Our run 8123, a bus ahead 8124 on the same pattern, a ping that lands late, and two feeds."""
    with psycopg.connect(database, autocommit=True) as conn:
        insert_pattern(conn, PID, V1)
        late = known("14:16:00", 800, inserted="14:40:00")
        insert_pings(conn, "8123", STST, [late if p.ping.tmstmp == late.ping.tmstmp else p for p in OWN])
        insert_pings(conn, "8124", STST - 600, every_30_s("14:05:00", 0, 400, 50))
        load_feed(conn, gtfs_zip(tmp_path / "a.zip"), published_at=None, fetched_at=FEED_A_FETCHED)
        load_feed(
            conn,
            gtfs_zip(tmp_path / "b.zip", stop_times_txt=FEED_B_STOP_TIMES),
            published_at=None,
            fetched_at=FEED_B_FETCHED,
        )
    return database


def rows_by_t(rows, vid="8123"):
    return {row.t: row for row in rows if row.vid == vid}


def test_no_feature_uses_an_input_known_after_t(day):
    with psycopg.connect(day) as conn:
        inputs = load_day(conn, DAY)
    rows = build_rows(inputs)

    assert len({r.vid for r in rows}) == 2
    for row in rows:
        assert row.inputs_known_at <= row.t
        # The same row from only what was known at t: nothing later could have changed it.
        assert build_rows(inputs.known_by(row.t), only_at=[row.t]) == [r for r in rows if r.t == row.t]


def test_a_ping_that_lands_late_is_used_only_from_when_it_landed(day):
    with psycopg.connect(day) as conn:
        rows = rows_by_t(build_rows(load_day(conn, DAY)))

    # At 14:16 the 14:16:00 ping has happened but isn't known: the newest known is 14:15:30's.
    assert rows[utc("14:16:00")].ping_age_s == 30.0
    assert rows[utc("14:16:00")].pdist == 400


def test_a_feed_fetched_after_t_is_not_used_for_schedule_deviation(day):
    with psycopg.connect(day) as conn:
        inputs = load_day(conn, DAY)
        feed_a = feed_in_force(conn, observed_at=utc("14:28:00"), service_date=DAY)
        feed_b = feed_in_force(conn, observed_at=utc("14:30:00"), service_date=DAY)
    rows = rows_by_t(build_rows(inputs))
    departed = rows[utc("14:28:00")].since_last_departure_s

    # Stop 1002 was due at 14:21:30 in feed A and at 14:20:00 in feed B, published at 14:30.
    before, after = rows[utc("14:28:00")], rows[utc("14:30:00")]
    assert before.feed_id == feed_a != feed_b == after.feed_id
    assert before.schedule_deviation_s == pytest.approx((utc("14:28:00") - utc("14:21:30")).total_seconds() - departed)
    assert after.schedule_deviation_s == pytest.approx(before.schedule_deviation_s + 90)
    assert [in_force(list(inputs.feeds), t).feed_id for t in (utc("14:28:00"), utc("14:30:00"))] == [feed_a, feed_b]


def test_feeds_covering_lists_every_feed_for_the_date(day):
    with psycopg.connect(day) as conn:
        feeds = feeds_covering(conn, DAY)

    assert [f.fetched_at for f in feeds] == [FEED_A_FETCHED, FEED_B_FETCHED]
    assert in_force(feeds, datetime(2026, 11, 19)) is None


def test_a_day_is_written_and_expanded_to_the_stops_ahead_within_the_horizon(day, tmp_path):
    with psycopg.connect(day, autocommit=True) as conn:
        rebuild_day(conn, DAY)
        grain = to_table(build_rows(load_day(conn, DAY)))
        path, written = write_day([grain], *open_store(str(tmp_path / "run_t"), {}), DAY)
        training = training_set(conn, *open_store(str(tmp_path / "run_t"), {}), DAY, DAY)
        arrivals = read_arrivals(conn, [DAY])
        expanded = expand(grain, arrivals, read_stops(conn))

    assert (path, written) == (day_path(str(tmp_path / "run_t"), DAY), grain.num_rows)
    assert pq.read_table(path).equals(grain)
    assert training.equals(expanded)
    rows = training.to_pylist()
    assert rows
    for row in rows:
        assert row["distance_left_ft"] > 0
        assert row["target_s"] <= HORIZON.total_seconds()
    at = {(r["vid"], r["t"], r["stpid"]): r for r in rows}
    row = at[("8123", utc("14:16:00"), "1002")]
    assert (row["distance_left_ft"], row["stops_left"]) == (3650 - 400, 1)
    # Bus 8124 ahead left 1002 before 14:16; it's our next stop, so its stretch to it is no time at all.
    assert row["ahead_since_stop_s"] > 0
    assert row["ahead_stretch_s"] == 0.0


def test_main_writes_a_file_for_each_day(day, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", day)

    assert main(["--out", str(tmp_path / "run_t"), DAY.isoformat()]) == 0
    assert pq.read_table(day_path(str(tmp_path / "run_t"), DAY)).num_rows > 0


def test_object_storage_needs_the_endpoint_and_region():
    with pytest.raises(ConfigurationError, match="AWS_ENDPOINT_URL"):
        open_store("s3://bucket/run_t", {})

    store, base = open_store("s3://bucket/run_t", {"AWS_ENDPOINT_URL": "http://localhost:1", "AWS_DEFAULT_REGION": "x"})
    assert (store.type_name, base) == ("s3", "bucket/run_t")
