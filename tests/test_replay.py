"""Tests for chicago_streets.labels.replay: departures as they became known (note 0008).

Every pattern and ping here is made up.
"""

import random
from datetime import datetime, timedelta

from chicago_streets.labels.labeller import Ping, Stop, label_run
from chicago_streets.labels.replay import Committed, Version, known_events, replay, version_at

T0 = datetime(2026, 12, 16, 15, 0, 0)  # Naive UTC.
V1 = datetime(2026, 12, 1)  # A pattern version's first_seen.
HOME = (41.88, -87.63)
LAG = 14  # Seconds from a ping's time to its commit, unless a test says otherwise.


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def stops(*points):
    return tuple(
        Stop(seq=n + 1, stpid=stpid, pdist=pdist, lat=HOME[0], lon=HOME[1]) for n, (stpid, pdist) in enumerate(points)
    )


def ping(seconds, pdist, *, known=None, pid=1):
    """A ping `seconds` after T0, committed `known` seconds after T0 (LAG later when not given)."""
    known = seconds + LAG if known is None else known
    return Committed(known_at=at(known), tmstmp=at(seconds), pid=pid, pdist=pdist, lat=HOME[0], lon=HOME[1])


def as_of(seen, when):
    """{(stpid, visit): event} from each departure's newest `Seen` at or before `when`, without the withdrawn."""
    newest = {}
    for s in seen:
        if s.known_at <= when:
            newest[(s.stpid, s.visit)] = s.event
    return {key: event for key, event in newest.items() if event is not None}


def changes(seen):
    """(seconds from T0 it became known, stpid, departure in seconds from T0 or None) per `Seen`."""
    return [
        (
            (s.known_at - T0).total_seconds(),
            s.stpid,
            None if s.event is None else round((s.event.departed_at - T0).total_seconds(), 3),
        )
        for s in seen
    ]


ONE_VERSION = {1: [Version(first_seen=V1, last_seen=at(-60))]}
ONE_STOP = {(1, V1): stops(("1000", 1000.0))}
THREE_STOPS = {(1, V1): stops(("A", 1000.0), ("B", 2000.0), ("C", 3000.0))}


# version_at


def test_a_ping_is_on_the_newest_version_fetched_at_or_before_it():
    versions = [Version(first_seen=at(0), last_seen=at(100)), Version(first_seen=at(200), last_seen=at(300))]

    assert version_at(at(50), versions, at(1000)) == at(0)
    assert version_at(at(200), versions, at(1000)) == at(200)
    assert version_at(at(-1), versions, at(1000)) is None


def test_a_ping_past_the_newest_known_version_s_last_seen_stays_on_it():
    # Nothing fetched by then shows the pattern changed, and last_seen was still moving.
    versions = [Version(first_seen=at(0), last_seen=at(100)), Version(first_seen=at(200), last_seen=at(300))]

    assert version_at(at(150), versions, at(199)) == at(0)
    assert version_at(at(500), versions, at(1000)) == at(200)


def test_a_ping_between_two_known_versions_has_none():
    versions = [Version(first_seen=at(0), last_seen=at(100)), Version(first_seen=at(200), last_seen=at(300))]

    assert version_at(at(100), versions, at(200)) == at(0)
    assert version_at(at(150), versions, at(200)) is None


def test_a_version_fetched_after_the_asking_time_is_not_used_even_for_a_ping_stamped_after_it():
    versions = [Version(first_seen=at(200), last_seen=at(300))]

    assert version_at(at(250), versions, at(199)) is None


# known_events


def test_a_ping_committed_after_the_asking_time_is_not_used():
    pings = [ping(0, 800), ping(40, 1150)]

    assert known_events(pings, ONE_VERSION, ONE_STOP, at=at(53)) == []
    assert [e.stpid for e in known_events(pings, ONE_VERSION, ONE_STOP, at=at(54))] == ["1000"]


def test_with_everything_known_the_events_are_label_run_s():
    pings = [ping(0, 800), ping(40, 1150), ping(70, 2100), ping(100, 3200)]
    placed = [Ping(tmstmp=p.tmstmp, pid=1, version=V1, pdist=p.pdist, lat=p.lat, lon=p.lon) for p in pings]

    events = known_events(reversed(pings), ONE_VERSION, THREE_STOPS, at=at(10_000))

    assert events == label_run(placed, THREE_STOPS)
    assert [e.stpid for e in events] == ["A", "B", "C"]


# replay


def test_a_departure_becomes_known_at_the_commit_of_the_first_ping_past_its_stop_and_is_written_once():
    pings = [ping(0, 800), ping(40, 1150), ping(70, 2100), ping(100, 2500)]

    seen = replay(pings, ONE_VERSION, THREE_STOPS)

    # A's departure doesn't change when the later pings arrive, so it has one row.
    assert changes(seen) == [(54.0, "A", 22.857), (84.0, "B", 66.842)]


def test_a_late_ping_revises_the_departure_beside_it_as_a_later_row():
    # The ping at 20 s is committed after the one at 40 s, and lands between the stop and the ping before it.
    pings = [ping(0, 800), ping(40, 1150), ping(20, 900, known=300)]

    seen = replay(pings, ONE_VERSION, ONE_STOP)

    assert changes(seen) == [(54.0, "1000", 22.857), (300.0, "1000", 28.0)]
    assert as_of(seen, at(299))[("1000", 1)].bracket_s == 40.0
    assert as_of(seen, at(300))[("1000", 1)].bracket_s == 20.0


def test_a_version_fetched_later_withdraws_the_departure_of_a_ping_in_its_gap():
    v2 = at(200)
    versions = {1: [Version(first_seen=V1, last_seen=at(50)), Version(first_seen=v2, last_seen=at(900))]}
    patterns = {(1, V1): stops(("1000", 1000.0)), (1, v2): stops(("1000", 1000.0))}
    # The second ping is after V1's last fetch and before V2's first.
    pings = [ping(0, 800), ping(100, 1150)]

    seen = replay(pings, versions, patterns)

    assert changes(seen) == [(114.0, "1000", 57.143), (200.0, "1000", None)]
    assert as_of(seen, at(199)).keys() == {("1000", 1)}
    assert as_of(seen, at(200)) == {}


def test_a_run_with_no_pings_has_no_changes():
    assert replay([], ONE_VERSION, ONE_STOP) == []


def test_reading_the_changes_as_of_any_time_gives_what_was_known_then():
    # A bus that creeps at its terminal (the start rule moves), then runs 12 stops with uneven commit lags and
    # one ping in ten committed minutes late.
    rng = random.Random(53)  # noqa: S311 - a repeatable run, not a secret
    patterns = {(1, V1): stops(*((f"S{n}", 1000.0 * n) for n in range(12)))}
    pings, pdist = [], 0.0
    for n in range(60):
        seconds = 30 * n
        pdist += 0.0 if n < 6 else rng.uniform(0, 400)
        late = rng.random() < 0.1
        pings.append(ping(seconds, pdist, known=seconds + rng.uniform(5, 40) + (rng.uniform(60, 600) if late else 0)))

    seen = replay(pings, ONE_VERSION, patterns)

    commits = sorted(p.known_at for p in pings)
    for when in [commits[0] - timedelta(seconds=1), *commits, *(c + timedelta(seconds=1) for c in commits)]:
        known = {(e.stpid, e.visit): e for e in known_events(pings, ONE_VERSION, patterns, at=when)}
        assert as_of(seen, when) == known
    assert [s.known_at for s in seen] == sorted(s.known_at for s in seen)
    # The run does revise itself: some departure has more than one row.
    assert len(seen) > len({(s.stpid, s.visit) for s in seen})
