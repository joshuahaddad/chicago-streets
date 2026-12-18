"""Tests for chicago_streets.labels.arrivals: stop departures from positions (note 0005).

Every pattern and ping here is made up. The tests on a recorded day are in test_arrivals_recorded.py.
"""

import json
import math
import random
import uuid
from datetime import date, datetime, time, timedelta

import psycopg
import pytest
from conftest import polled, vehicle

from chicago_streets.ingest import writer
from chicago_streets.ingest.bus_tracker.patterns import Pattern
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.pattern_store import write_request
from chicago_streets.labels.arrivals import MAX_SPEED, STALE_GAP, Ping, Stop, label_run, main, placed, rebuild_day

T0 = datetime(2026, 12, 16, 15, 0, 0)  # Naive UTC.
V1 = datetime(2026, 12, 1)  # A pattern version's first_seen.
V2 = datetime(2026, 12, 2)
HOME = (41.88, -87.63)  # Where every made-up stop and ping is, unless a test moves it.


def stops(*points, seq_step=1):
    """A pattern's stops from (stpid, pdist) pairs, numbered from `seq_step` in steps of `seq_step`."""
    return tuple(
        Stop(seq=seq_step * (n + 1), stpid=stpid, pdist=pdist, lat=HOME[0], lon=HOME[1])
        for n, (stpid, pdist) in enumerate(points)
    )


def ping(seconds, pdist, *, pid=1, version=V1, at=HOME):
    return Ping(tmstmp=T0 + timedelta(seconds=seconds), pid=pid, version=version, pdist=pdist, lat=at[0], lon=at[1])


def east(feet):
    """A point `feet` east of HOME."""
    return (HOME[0], HOME[1] + feet / (364_000 * math.cos(math.radians(HOME[0]))))


def seconds(at):
    return None if at is None else round((at - T0).total_seconds(), 3)


def times(events):
    """(stpid, arrival, departure, bracket) per event, times in seconds from T0."""
    return [(e.stpid, seconds(e.arrived_at), seconds(e.departed_at), e.bracket_s) for e in events]


ONE_STOP = {(1, V1): stops(("1000", 1000.0))}
FOUR_STOPS = {(1, V1): stops(("S1", 0.0), ("S2", 1000.0), ("S3", 2000.0), ("S4", 3000.0))}


# Interpolation


def test_mid_route_with_no_ping_at_the_stop_arrival_and_departure_are_the_same_time():
    # The note's example: A at 0 s, 800 ft; B at 40 s, 1,150 ft; a stop at 1,000 ft.
    events = label_run([ping(0, 800), ping(40, 1150)], ONE_STOP)

    assert times(events) == [("1000", 22.857, 22.857, 40.0)]


def test_a_ping_at_the_stop_gives_its_own_time_and_the_terminal_departure_is_the_last_layover_ping():
    pings = [ping(0, 0), ping(30, 0), ping(60, 0), ping(90, 500), ping(120, 1000), ping(150, 1000), ping(180, 1400)]

    events = label_run(pings, FOUR_STOPS)

    # No ping comes before the first stop, so it has no arrival. A bus dwelling at S2 arrives at the first ping
    # there and departs at the last.
    assert times(events) == [("S1", None, 60.0, 30.0), ("S2", 120.0, 150.0, 30.0)]


def test_a_stop_with_no_ping_after_it_gets_no_row():
    events = label_run([ping(0, 0), ping(30, 900), ping(60, 1000)], FOUR_STOPS)

    assert [e.stpid for e in events] == ["S1"]


# Gaps and bad pings


def test_a_ten_minute_gap_across_three_stops_still_gives_times_and_stores_the_bracket():
    events = label_run([ping(0, 800), ping(600, 2200)], {(1, V1): stops(("A", 1000.0), ("B", 1500.0), ("C", 2000.0))})

    assert times(events) == [("A", 85.714, 85.714, 600.0), ("B", 300.0, 300.0, 600.0), ("C", 514.286, 514.286, 600.0)]


def test_a_ping_that_goes_backwards_is_dropped():
    # Kept, the 300 ft ping would put the 600 ft stop at 75 s.
    pattern = {(1, V1): stops(("S0", 0.0), ("S", 600.0))}

    events = label_run([ping(0, 0), ping(30, 500), ping(60, 300), ping(90, 900)], pattern)

    assert times(events) == [("S0", None, 0.0, 30.0), ("S", 45.0, 45.0, 60.0)]


def test_a_ping_that_jumps_ahead_too_fast_is_dropped_and_the_next_is_measured_from_the_last_good_one():
    # 5,000 ft in 30 s is about 114 mph. Kept, it would also drop the 1,000 and 1,500 ft pings as backwards.
    pings = [ping(0, 0), ping(30, 500), ping(60, 5500), ping(90, 1000), ping(120, 1500)]

    events = label_run(pings, {(1, V1): stops(("S", 1200.0))})

    assert times(events) == [("S", 102.0, 102.0, 30.0)]


def test_seventy_mph_is_kept_and_anything_faster_is_dropped():
    fastest = MAX_SPEED * 30  # 3,080 ft in 30 s.
    pattern = {(1, V1): stops(("S", 10.0))}

    assert times(label_run([ping(0, 0), ping(30, fastest)], pattern)) == [("S", 0.097, 0.097, 30.0)]
    assert label_run([ping(0, 0), ping(30, fastest + 1)], pattern) == []


def test_a_ping_on_a_pattern_version_not_stored_is_set_aside():
    pings = [ping(0, 800), ping(20, 1000, version=V2), ping(40, 1150)]

    assert times(label_run(pings, ONE_STOP)) == [("1000", 22.857, 22.857, 40.0)]


# Pings that aren't where their pdist says


def test_a_bus_that_waits_elsewhere_at_pdist_0_and_then_at_the_terminal_departs_from_the_terminal():
    # Bus 7946 on 2026-12-10: at 0 ft eight miles away, quiet for 54 minutes, then at 0 ft at the first stop.
    away = [ping(30 * n, 0, at=east(42_000)) for n in range(4)]
    terminal = [ping(3300 + 30 * n, 0) for n in range(5)]
    trip = [ping(3450, 600), ping(3480, 1300)]

    events = label_run(away + terminal + trip, EVERY_1000)

    assert placed(away + terminal + trip, EVERY_1000) == terminal + trip
    assert times(events)[0] == ("S0", None, 3420.0, 30.0)


def test_a_ping_at_pdist_0_away_from_the_first_stop_is_set_aside_whatever_the_gap():
    # Bus 1171 on 2026-12-10: at the first stop, then 6 minutes later 5,000 ft up the route still reporting 0 ft.
    pings = [ping(0, 0), ping(359, 0, at=east(5000)), ping(390, 5829, at=east(5800)), ping(420, 6742, at=east(6700))]

    events = label_run(pings, EVERY_1000)

    # Kept, the stale 0 would put the first stop's departure at 359 s.
    assert times(events)[0] == ("S0", None, 0.0, 390.0)


def test_a_stale_ping_after_a_silence_is_set_aside():
    # Bus 8214 on 2026-12-10: after 30 minutes the first ping repeats the last distance, miles from the last place.
    pings = [ping(0, 1000), ping(30, 1500), ping(1830, 1500, at=east(9000)), ping(1860, 10000, at=east(9100))]

    events = label_run(pings, EVERY_1000)

    # Kept, it would drop the 10,000 ft ping as too fast and the run would end at 1,500 ft.
    assert placed(pings, EVERY_1000) == [pings[0], pings[1], pings[3]]
    assert times(events)[1] == ("S2", 137.647, 137.647, 1830.0)


def test_a_ping_is_stale_only_after_a_silence_of_stale_gap():
    seconds = STALE_GAP.total_seconds()
    pings = [ping(0, 1000), ping(30, 1500), ping(30 + seconds - 1, 1500, at=east(9000))]
    silent = [ping(0, 1000), ping(30, 1500), ping(30 + seconds, 1500, at=east(9000))]

    assert placed(pings, EVERY_1000) == pings
    assert placed(silent, EVERY_1000) == silent[:2]


def test_the_pings_after_a_stale_one_are_set_aside_while_their_pdist_stays_frozen():
    pings = [
        ping(0, 1000),
        ping(30, 1500),
        ping(1830, 1500, at=east(9000)),
        ping(1860, 1520, at=east(9300)),
        ping(1890, 10000, at=east(9400)),
    ]

    assert placed(pings, EVERY_1000) == [pings[0], pings[1], pings[4]]


def test_a_ping_on_another_pattern_version_is_never_stale():
    # After a change with no stop on both patterns, 1,500 ft on the new pattern is another place.
    patterns = {(1, V1): EVERY_1000[(1, V1)], (3, V2): stops(("X1", 0.0), ("X2", 2000.0))}
    pings = [ping(0, 1000), ping(30, 1500), ping(330, 1500, pid=3, version=V2, at=east(9000))]
    pings += [ping(360, 2500, pid=3, version=V2, at=east(10_000))]

    assert [e.stpid for e in label_run(pings, patterns)] == ["S1", "X2"]


def test_a_parked_bus_whose_position_drifts_across_a_silence_is_kept():
    pings = [ping(0, 5000), ping(30, 5000), ping(330, 5000, at=east(800)), ping(360, 5600)]

    assert placed(pings, EVERY_1000) == pings


def test_a_bus_that_creeps_forward_at_the_terminal_and_goes_back_departs_from_its_last_ping_there():
    pings = [
        ping(0, 0),
        ping(30, 0),
        ping(60, 40),
        ping(90, 40),
        ping(120, 0),
        ping(150, 0),
        ping(180, 600),
        ping(210, 1300),
    ]

    events = label_run(pings, EVERY_1000)

    # The first departure is at 30 s, 0 ft to 40 ft; the bus goes back to the stop and leaves at 150 s.
    assert times(events)[0] == ("S0", None, 150.0, 30.0)


def test_a_mid_route_ping_at_pdist_0_is_not_the_start():
    # Bus 8270 on 2026-12-10: 11 minutes quiet, then 0 ft two miles up the route, then 13,304 ft.
    pings = [ping(0, 0), ping(78, 65), ping(110, 748, at=east(550)), ping(767, 0, at=east(12_274))]
    pings += [ping(793, 13304, at=east(12_500)), ping(823, 14255, at=east(13_400))]

    events = label_run(pings, EVERY_1000)

    assert times(events)[0] == ("S0", None, 0.0, 78.0)
    assert [e.stpid for e in events][-1] == "S14"


# Where the trip starts


EVERY_1000 = {(1, V1): stops(*((f"S{n}", 1000.0 * n) for n in range(32)))}


def test_a_run_that_drives_to_its_first_stop_under_the_trip_starts_at_its_last_ping_there():
    # Bus 4364's run on 2026-12-10: 30,403 ft falling to 12,317 ft, then 0 at the first stop, then the trip.
    deadhead = [ping(0, 30403), ping(120, 25010), ping(240, 18890), ping(360, 12317), ping(420, 0), ping(450, 0)]
    trip = [ping(480, 600), ping(510, 1300), ping(540, 2100)]

    events = label_run(deadhead + trip, EVERY_1000)

    # Kept, the 30,403 ft ping would drop every ping of the trip until it passed 30,403 ft.
    # The pings before the start are set aside, so the first stop has no arrival, as at a layover.
    assert times(events) == [("S0", None, 450.0, 30.0), ("S1", 497.143, 497.143, 30.0), ("S2", 536.25, 536.25, 30.0)]


def test_a_run_that_drives_back_past_closely_spaced_stops_counts_none_of_them():
    near = (("S0", 0.0), ("S1", 8934.0), ("S2", 9529.0), ("S3", 10747.0), ("S4", 11236.0), ("S5", 12000.0))
    pattern = {(1, V1): stops(*near)}
    deadhead = [ping(30 * n, 11400.0 - 800 * n) for n in range(14)] + [ping(420, 400), ping(450, 0), ping(480, 0)]
    trip = [ping(510 + 30 * n, 900.0 * (n + 1)) for n in range(14)]

    events = label_run(deadhead + trip, pattern)

    assert [(e.stpid, e.seq) for e in events] == [("S0", 1), ("S1", 2), ("S2", 3), ("S3", 4), ("S4", 5), ("S5", 6)]
    assert times(events)[0] == ("S0", None, 480.0, 30.0)


def test_a_run_first_seen_mid_trip_starts_at_its_first_ping():
    pings = [ping(0, 5800), ping(30, 6300), ping(60, 6900)]

    assert times(label_run(pings, EVERY_1000)) == [("S6", 12.0, 12.0, 30.0)]


def test_a_ping_too_fast_from_the_last_is_skipped_and_does_not_move_the_start():
    # 9,000 ft is 73 mph on from 5,800 ft. Taken as the last ping, the step back to 6,300 ft would restart the
    # search, and the trip would start at 6,900 ft and lose S6.
    pings = [ping(0, 5800), ping(30, 9000), ping(60, 6300), ping(90, 6900), ping(120, 7500)]

    assert [e.stpid for e in label_run(pings, EVERY_1000)] == ["S6", "S7"]


def test_a_run_that_waits_just_past_its_first_stop_after_driving_there_starts_at_its_first_departure():
    # As bus 4364, but laid over 50 ft past the first stop, so no ping is at or before it.
    deadhead = [ping(0, 30403), ping(120, 25010), ping(240, 18890), ping(360, 12317), ping(420, 50), ping(450, 50)]
    trip = [ping(480, 600), ping(510, 1300), ping(540, 2100)]

    assert [e.stpid for e in label_run(deadhead + trip, EVERY_1000)] == ["S1", "S2"]


def test_a_spike_on_the_drive_to_the_first_stop_does_not_start_the_trip():
    # 20,000 ft is 175 mph on from 12,317 ft. Counted, it would start the trip at 12,317 ft and drop the trip's pings.
    deadhead = [ping(0, 30403), ping(360, 12317), ping(390, 20000), ping(420, 50), ping(450, 50)]
    trip = [ping(480, 600), ping(510, 1300), ping(540, 2100)]

    assert [e.stpid for e in label_run(deadhead + trip, EVERY_1000)] == ["S1", "S2"]


def test_a_run_that_changes_version_before_its_second_stop_starts_at_its_first_departure():
    # The terminal creep rule reads the first version's stops, so it stands down and the creep at 30 s counts.
    patterns = {(1, V1): EVERY_1000[(1, V1)], (1, V2): EVERY_1000[(1, V1)]}
    pings = [ping(0, 0), ping(30, 0), ping(60, 40), ping(90, 40), ping(120, 0), ping(150, 0)]
    pings += [ping(180, 600, version=V2), ping(210, 1300, version=V2)]

    assert times(label_run(pings, patterns))[0] == ("S0", None, 30.0, 30.0)


def test_a_run_first_seen_mid_trip_that_sits_at_a_stop_keeps_the_stops_arrival():
    # The first crossing is from the second 5,000 ft ping; the 4,800 ft ping before the bus got there gives S5's
    # arrival.
    pings = [ping(0, 4600), ping(30, 4800), ping(60, 5000), ping(90, 5000), ping(120, 5300)]

    assert times(label_run(pings, EVERY_1000)) == [("S5", 60.0, 90.0, 30.0)]


def test_a_run_that_never_departs_a_stop_gets_no_rows():
    pings = [ping(0, 3100), ping(30, 2400), ping(60, 1500), ping(90, 1500)]

    assert label_run(pings, EVERY_1000) == []


# Detours


OLD = stops(("S1", 0.0), ("S2", 1000.0), ("S3", 2000.0), ("S4", 3000.0))
# A detour after S3, on its own distances: S3 is at 2,100 ft on it.
NEW = stops(("S1", 0.0), ("S2", 1000.0), ("S3", 2100.0), ("D1", 2800.0), ("S4", 3600.0), seq_step=10)
DETOUR = {(1, V1): OLD, (2, V2): NEW}


def test_a_run_that_changes_pid_gets_one_row_at_the_stop_on_both_patterns_on_the_new_pid():
    pings = [
        ping(0, 0),
        ping(30, 500),
        ping(60, 1100),
        ping(90, 2300, pid=2, version=V2),
        ping(120, 2900, pid=2, version=V2),
        ping(150, 3700, pid=2, version=V2),
    ]

    events = label_run(pings, DETOUR)

    assert [(e.pid, e.version, e.seq, e.stpid, e.visit) for e in events] == [
        (1, V1, 1, "S1", 1),
        (1, V1, 2, "S2", 1),
        (2, V2, 30, "S3", 1),
        (2, V2, 40, "D1", 1),
        (2, V2, 50, "S4", 1),
    ]
    # S3 is 900 ft on from the last old ping and 200 ft before the first new one: 60 s + 30 s x 900 / 1,100.
    assert times(events)[2] == ("S3", 84.545, 84.545, 30.0)
    # After the join, distance runs on from S3 on the new pattern: D1 is 500 ft past the 2,300 ft ping.
    assert times(events)[3:] == [("D1", 115.0, 115.0, 30.0), ("S4", 146.25, 146.25, 30.0)]


def test_a_change_with_no_stop_on_both_patterns_starts_the_run_again_from_the_new_ping():
    other = stops(("X1", 0.0), ("X2", 500.0), ("X3", 1000.0))
    pings = [ping(0, 0), ping(30, 1100), ping(60, 100, pid=3, version=V2), ping(90, 600, pid=3, version=V2)]

    events = label_run(pings, {(1, V1): OLD, (3, V2): other})

    # No time comes from the two pings either side of the change, and X1 lies before the new pattern's first ping.
    assert times(events) == [("S1", None, 0.0, 30.0), ("S2", 27.273, 27.273, 30.0), ("X2", 84.0, 84.0, 30.0)]


def test_a_change_of_pid_at_the_stop_on_both_patterns_joins_there():
    pings = [ping(0, 0), ping(30, 1000), ping(60, 2000), ping(90, 2400, pid=2, version=V2)]
    pings += [ping(120, 2900, pid=2, version=V2)]

    events = label_run(pings, DETOUR)

    assert [(e.pid, e.stpid) for e in events] == [(1, "S1"), (1, "S2"), (2, "S3"), (2, "D1")]
    assert times(events)[2] == ("S3", 60.0, 60.0, 30.0)


def test_a_stop_on_both_patterns_that_the_new_ping_has_not_reached_does_not_join_them():
    # S2 is on both, but the first new ping is at 100 ft: the run starts again there.
    pings = [ping(0, 0), ping(30, 500), ping(60, 100, pid=2, version=V2), ping(90, 1100, pid=2, version=V2)]

    events = label_run(pings, DETOUR)

    assert [(e.pid, e.stpid, seconds(e.departed_at)) for e in events] == [(1, "S1", 0.0), (2, "S2", 87.0)]


def test_a_ping_too_fast_across_a_pid_change_is_dropped():
    # 5,000 ft on the new pattern is 4,500 ft on from the last ping in 30 s, 102 mph.
    pings = [ping(0, 0), ping(30, 500), ping(60, 5000, pid=2, version=V2), ping(120, 3000, pid=2, version=V2)]

    events = label_run(pings, DETOUR)

    assert times(events)[1] == ("S2", 48.0, 48.0, 90.0)


# Visits and order


def test_a_pattern_that_visits_a_stop_twice_gives_visits_one_and_two():
    loop = {(1, V1): stops(("A", 0.0), ("L", 1000.0), ("B", 2000.0), ("L", 3000.0), ("C", 4000.0))}
    pings = [ping(30 * n, 600.0 * n) for n in range(9)]

    events = label_run(pings, loop)

    assert [(e.stpid, e.visit, e.seq) for e in events] == [
        ("A", 1, 1),
        ("L", 1, 2),
        ("B", 1, 3),
        ("L", 2, 4),
        ("C", 1, 5),
    ]


@pytest.mark.parametrize("seed", range(20))
def test_departures_never_decrease_along_a_run_whatever_the_pings_do(seed):
    rng = random.Random(seed)  # noqa: S311 - a repeatable walk, not a secret
    pattern = {(1, V1): stops(*((f"S{n}", 400.0 * n) for n in range(60)))}
    pdist = 0.0
    pings = []
    for n in range(80):
        pdist += rng.choice([0, 0, 200, 500, 900, -300, 6000])  # Dwells, moves, backwards jumps and spikes.
        pings.append(ping(30 * n + rng.randint(-5, 5), max(pdist, 0.0)))

    events = label_run(pings, pattern)

    assert events
    departures = [e.departed_at for e in events]
    assert departures == sorted(departures)
    assert all(e.arrived_at is None or e.arrived_at <= e.departed_at for e in events)


# The rebuild of one service day

DAY = date(2026, 12, 16)  # CST: local times are 6 hours behind UTC.
PID = 9001
STOP_RECORDS = [("9101", 0.0), ("9102", 1000.0), ("9103", 2000.0), ("9104", 3000.0)]


def pattern_record(pid, stop_records):
    return {
        "pid": pid,
        "ln": 3000.0,
        "rtdir": "Eastbound",
        "pt": [
            {"seq": n + 1, "lat": 41.88, "lon": -87.63 + n / 1000, "typ": "S", "stpid": stpid, "stpnm": f"Stop {stpid}",
             "pdist": pdist}
            for n, (stpid, pdist) in enumerate(stop_records)
        ],
    }  # fmt: skip


def fetch(conninfo, started, *, asked, held=(), error=None, body=None, first_positions=None):
    """Log one getpatterns request for the `asked` pids whose body holds the `held` ones (or is `body`), and store
    those."""
    records = [pattern_record(pid, STOP_RECORDS) for pid in held]
    raw = None if error else body or json.dumps({"bustime-response": {"ptr": records}}).encode()
    record = RequestRecord(
        request=RequestArgs(call="getpatterns", params={"pid": ",".join(map(str, asked))}),
        raw=raw,
        http_status=None if error else 200,
        error=error,
        request_start_time=started,
        request_end_time=started + timedelta(seconds=1),
        parsed=tuple(Pattern.from_record(r) for r in records),
    )
    with psycopg.connect(conninfo, autocommit=True) as conn:
        write_request(
            conn,
            poll_id=uuid.uuid5(uuid.NAMESPACE_URL, started.isoformat()),
            request_number=1,
            record=record,
            first_positions=first_positions or {},
        )


def run_positions(conninfo, *, vid, stst, start, day=DAY):
    """A run's pings every 30 s from `start` (local HH:MM:SS on `day`): a layover at 0 ft, then on past every stop."""
    first = datetime.combine(day, time.fromisoformat(start))
    vehicles = [
        vehicle(vid=vid, tmstmp=(first + timedelta(seconds=30 * n)).strftime("%Y%m%d %H:%M:%S"), pid=PID,
                pdist=pdist, stsd=day.isoformat(), stst=stst)
        for n, pdist in enumerate([0, 0, 600, 1400, 2100, 3100])
    ]  # fmt: skip
    with psycopg.connect(conninfo, autocommit=True) as conn:
        writer.write_request(conn, polled(*vehicles, poll_id=uuid.uuid5(uuid.NAMESPACE_URL, vid)))


@pytest.fixture
def recorded(database):
    """Two runs on DAY, one before the pid's first fetch and one between two fetches, with a failed and a short
    fetch between those two."""
    run_positions(database, vid="8001", stst=25200, start="07:00:00")  # 13:00 UTC.
    run_positions(database, vid="8002", stst=32400, start="09:00:00")  # 15:00 UTC.
    # Pid 9999 is never fetched, so this ping has no pattern version and is set aside.
    unstored = vehicle(vid="8001", tmstmp="20261216 07:01:15", pid=9999, pdist=500, stsd=DAY.isoformat(), stst=25200)
    with psycopg.connect(database, autocommit=True) as conn:
        writer.write_request(conn, polled(unstored, poll_id=uuid.uuid5(uuid.NAMESPACE_URL, "unstored")))
    fetch(
        database, datetime(2026, 12, 16, 14), asked=[PID], held=[PID], first_positions={PID: datetime(2026, 12, 16, 13)}
    )
    fetch(database, datetime(2026, 12, 16, 14, 30), asked=[PID], error="Transient")
    fetch(database, datetime(2026, 12, 16, 15, 1), asked=[PID, 9002], held=[9002])  # Its body lacks 9001.
    fetch(database, datetime(2026, 12, 16, 16), asked=[PID], held=[PID])
    return database


def stored(conninfo):
    with psycopg.connect(conninfo) as conn:
        return conn.execute("""
            SELECT stsd, vid, stst, stpid, visit, pid, version_first_seen, seq, arrived_at, departed_at, bracket_s,
                   pattern_gap_s, pattern_backfilled
            FROM arrivals ORDER BY stsd, vid, stst, departed_at
        """).fetchall()


def rebuild(conninfo, day=DAY):
    with psycopg.connect(conninfo, autocommit=True) as conn:
        return rebuild_day(conn, day)


def test_a_rebuild_labels_each_run_and_takes_the_pattern_gap_from_successful_fetches_only(recorded):
    result = rebuild(recorded)

    rows = stored(recorded)
    assert (result.runs, result.rows) == (2, 8)
    first, second = rows[:4], rows[4:]
    version = datetime(2026, 12, 16, 13)
    assert [r[:8] for r in first] == [
        (DAY, "8001", 25200, stpid, 1, PID, version, seq) for seq, (stpid, _) in enumerate(STOP_RECORDS, 1)
    ]
    assert [r[9] for r in first] == [
        datetime(2026, 12, 16, 13, 0, 30),
        datetime(2026, 12, 16, 13, 1, 15),
        datetime(2026, 12, 16, 13, 1, 55, 714286),
        datetime(2026, 12, 16, 13, 2, 27),
    ]
    # Before the pid's first fetch: backfilled, and no fetch before it to measure a gap from.
    assert {r[11:] for r in first} == {(None, True)}
    # Between the 14:00 and 16:00 fetches: the failed request and the one whose body lacks the pid don't count.
    assert {r[11:] for r in second} == {(7200.0, False)}


def test_fetches_outside_the_days_window_count_and_a_body_that_does_not_parse_does_not(database):
    run_positions(database, vid="8002", stst=32400, start="09:00:00")  # 15:00 UTC.
    fetch(
        database, datetime(2026, 12, 15, 20), asked=[PID], held=[PID], first_positions={PID: datetime(2026, 12, 15, 19)}
    )
    fetch(database, datetime(2026, 12, 16, 14), asked=[PID], body=b"not json")
    fetch(database, datetime(2026, 12, 17, 18), asked=[PID], held=[PID])

    rebuild(database)

    # From Dec 15 20:00 to Dec 17 18:00, both outside the day's [06:00, +30 h) window.
    assert {r[11:] for r in stored(database)} == {(46 * 3600.0, False)}


def test_an_event_after_the_first_fetch_but_before_the_watchers_first_sweep_is_backfilled(database):
    # As on 2026-12-14: one fetch at 03:12, then none until the watcher's first sweep, the next day at 02:20.
    day = date(2026, 12, 14)
    run_positions(database, vid="8001", stst=25200, start="07:00:00", day=day)
    fetch(
        database,
        datetime(2026, 12, 14, 3, 12),
        asked=[PID],
        held=[PID],
        first_positions={PID: datetime(2026, 12, 14, 3)},
    )
    fetch(database, datetime(2026, 12, 15, 2, 20, 3), asked=[PID], held=[PID])

    rebuild(database, day)

    assert {r[11:] for r in stored(database)} == {(83_283.0, True)}


def test_a_rebuild_of_a_day_is_idempotent_and_leaves_other_days_alone(recorded):
    rebuild(recorded)
    with psycopg.connect(recorded, autocommit=True) as conn:
        conn.execute("""
            INSERT INTO arrivals (stsd, vid, stst, stpid, visit, pid, version_first_seen, seq, departed_at, bracket_s,
                                  pattern_backfilled)
            VALUES ('2026-12-15', '8001', 25200, '9101', 1, %s, '2026-12-16 13:00', 1, '2026-12-15 13:00', 30, true)
        """, (PID,))  # fmt: skip
    before = stored(recorded)

    rebuild(recorded)

    assert stored(recorded) == before
    assert len(before) == 9


def test_main_rebuilds_the_days_it_is_given(recorded, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", recorded)

    assert main([DAY.isoformat()]) == 0
    assert len(stored(recorded)) == 8


def test_main_fails_without_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert main([DAY.isoformat()]) == 1
