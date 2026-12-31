"""Each verdict, from pings made to earn it, and that the verdicts agree with the labels."""

from datetime import datetime, timedelta

import pytest

from chicago_streets.labels.replay import Version
from chicago_streets_explorer.verdicts import judge_run
from explorer_tests.made_up import PATTERNS, V1, VERSIONS, east, ping


def verdicts(*pings, versions=VERSIONS):
    return judge_run(pings, versions, PATTERNS).verdicts


def test_a_clean_run_is_all_kept_with_speeds_from_the_ping_before():
    run = judge_run([ping(0, 0), ping(30, 440), ping(60, 1320)], VERSIONS, PATTERNS)

    assert run.verdicts == ["kept", "kept", "kept"]
    assert run.speeds[0] is None
    assert run.speeds[1:] == pytest.approx([10, 20])  # 14.67 ft/s is 10 mph.
    assert run.versions == [V1, V1, V1]
    assert run.stops_expected == 5
    assert [e.stpid for e in run.events] == ["S1", "S2"]


def test_a_pid_never_stored_and_a_ping_between_versions_are_no_pattern():
    changed = V1 + timedelta(days=30)
    versions = {
        1: [Version(first_seen=V1, last_seen=ping(20, 0).tmstmp), Version(first_seen=changed, last_seen=changed)]
    }

    assert verdicts(ping(0, 0), ping(30, 100, pid=99)) == ["kept", "no_pattern"]
    # The second ping is after the old version was last fetched, and before the new one was first fetched.
    assert verdicts(ping(0, 0), ping(30, 100), versions=versions) == ["kept", "no_pattern"]


def test_a_run_with_no_stored_pattern_expects_no_known_number_of_stops():
    run = judge_run([ping(0, 0, pid=99)], VERSIONS, PATTERNS)

    assert (run.verdicts, run.stops_expected, run.events) == (["no_pattern"], None, [])


def test_pdist_zero_far_from_the_first_stop_is_off_start():
    assert verdicts(ping(0, 0, at=east(-1600)), ping(30, 0), ping(60, 500)) == ["off_start", "kept", "kept"]


def test_a_frozen_pdist_after_a_silence_is_stale_and_so_are_the_frozen_pings_after_it():
    far = east(6000)
    pings = [ping(0, 0), ping(30, 1100), ping(200, 1100, at=far), ping(230, 1120, at=far), ping(260, 6500)]

    assert verdicts(*pings) == ["kept", "kept", "stale", "stale", "kept"]


def test_layover_pings_before_the_last_one_at_the_first_stop_are_before_the_start():
    assert verdicts(ping(0, 0), ping(30, 0), ping(60, 0), ping(90, 600), ping(120, 1200)) == [
        "before_start",
        "before_start",
        "kept",
        "kept",
        "kept",
    ]


def test_a_drive_to_the_first_stop_under_the_trip_is_before_the_start():
    pings = [ping(0, 2500), ping(30, 1500), ping(60, 200), ping(90, 0), ping(120, 600), ping(150, 1200)]

    assert verdicts(*pings) == ["before_start"] * 3 + ["kept"] * 3


def test_a_ping_going_back_is_backward_and_one_over_70_mph_is_too_fast():
    pings = [ping(0, 0), ping(30, 1100), ping(60, 1000), ping(90, 8500), ping(120, 2100)]

    # 7,400 ft in 60 s from the last kept ping is 84 mph.
    assert verdicts(*pings) == ["kept", "kept", "backward", "too_fast", "kept"]


def test_a_run_that_changes_pid_is_kept_across_the_change_with_distance_running_on():
    # S2 joins the patterns. The bus is 200 ft short of it on pattern 1, then 100 ft past it on pattern 2.
    pings = [ping(0, 0), ping(30, 800), ping(60, 600, pid=2), ping(90, 550, pid=2), ping(120, 1600, pid=2)]

    run = judge_run(pings, VERSIONS, PATTERNS)

    assert run.verdicts == ["kept", "kept", "kept", "backward", "kept"]
    assert run.speeds[2] == pytest.approx(300 / 30 * 3600 / 5280)
    assert run.speeds[4] == pytest.approx(1000 / 60 * 3600 / 5280)
    assert run.stops_expected == 1 + 3  # S1 on pattern 1, then S2, D3 and D4 on pattern 2.
    assert [(e.pid, e.stpid) for e in run.events] == [(1, "S1"), (2, "S2"), (2, "D3")]


def test_a_ping_too_fast_on_the_new_pid_is_too_fast_and_the_next_one_joins():
    pings = [ping(0, 0), ping(30, 800), ping(31, 1400, pid=2), ping(90, 1600, pid=2)]

    assert verdicts(*pings) == ["kept", "kept", "too_fast", "kept"]


def test_a_pid_with_no_shared_stop_ahead_starts_a_new_track_with_no_speed():
    pings = [ping(0, 0), ping(30, 1100), ping(60, 700, pid=2), ping(90, 1600, pid=2)]

    run = judge_run(pings, VERSIONS, PATTERNS)

    assert run.verdicts == ["kept"] * 4
    assert run.speeds[2] is None
    assert run.stops_expected == 5 + 4


def test_a_version_fetched_after_the_run_counts_as_the_labels_last_step_has_it():
    # The later version shows the ping was in a gap, though it was fetched days after.
    later = datetime(2026, 12, 19)
    gap = {1: [Version(first_seen=V1, last_seen=V1), Version(first_seen=later, last_seen=later)]}

    assert verdicts(ping(0, 0), versions=gap) == ["no_pattern"]
