"""Tests for chicago_streets.ingest.bus_tracker.retry: what each answer means for each ID asked."""

from datetime import date, datetime

import pytest
from conftest import NO_DATA, SERVER_ERROR

from chicago_streets.ingest.bus_tracker.errors import DailyLimitExceeded, KeyRejected, RequestRejected
from chicago_streets.ingest.bus_tracker.response import ErrorEntry, Parsed
from chicago_streets.ingest.bus_tracker.retry import IdResult, Stop, answered, classify
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle


def bus(vid, rt):
    return Vehicle(
        vid=vid,
        tmstmp=datetime(2026, 11, 20, 14, 15, 30),
        lat=41.88,
        lon=-87.63,
        hdg=358,
        pid=5432,
        rt=rt,
        des="Howard",
        pdist=12400,
        dly=False,
        spd=14,
        tatripid="1001",
        tablockid="22 -701",
        origtatripno="260001",
        zone=None,
        mode=1,
        psgld=None,
        stopid=None,
        stopstatus=None,
        timepointid=None,
        sequence=None,
        gtfsseq=None,
        srvtmstmp=None,
        blk=None,
        stst=None,
        stsd=date(2026, 11, 20),
    )


def parsed(*vehicles, dropped=(), errors=()):
    return Parsed(records=vehicles, ids=tuple(v.rt for v in vehicles), dropped_ids=tuple(dropped), errors=tuple(errors))


def test_each_route_is_done_empty_or_pending():
    attempt = parsed(
        bus("1", "22"),
        bus("2", "36"),
        dropped=["36"],
        errors=[
            ErrorEntry(msg=NO_DATA, about="8"),
            ErrorEntry(msg=SERVER_ERROR, about="9"),
        ],
    )

    assert classify(attempt, requested=("22", "36", "8", "9")) == {
        "22": IdResult(status="done", records=(bus("1", "22"),), dropped=0),
        "36": IdResult(status="pending", records=(bus("2", "36"),), dropped=1),
        "8": IdResult(status="empty", records=(), dropped=0),
        "9": IdResult(status="pending", records=(), dropped=0),
    }


@pytest.mark.parametrize("msg", [NO_DATA, "No arrival times"])
def test_a_vehicle_with_nothing_to_predict_is_empty_and_the_rest_are_kept(msg):
    # Asked by vehicle, CTA says "No arrival times" for one bus beside the others' predictions (#54).
    attempt = parsed(bus("1", "22"), errors=[ErrorEntry(msg=msg, about="8")])

    outcome = classify(attempt, requested=("22", "8"))

    assert {rt: r.status for rt, r in outcome.items()} == {"22": "done", "8": "empty"}


def test_a_server_error_naming_no_route_leaves_every_route_pending():
    attempt = parsed(bus("1", "22"), errors=[ErrorEntry(msg=SERVER_ERROR, about=None)])

    outcome = classify(attempt, requested=("22", "36"))

    assert {rt: r.status for rt, r in outcome.items()} == {"22": "pending", "36": "pending"}
    assert outcome["22"].records == (bus("1", "22"),)


def test_a_dropped_record_with_no_route_leaves_every_route_pending():
    outcome = classify(parsed(bus("1", "22"), dropped=[None]), requested=("22", "36"))

    assert {rt: r.status for rt, r in outcome.items()} == {"22": "pending", "36": "pending"}


@pytest.mark.parametrize(
    ("msg", "stops_with"),
    [
        ("Transaction limit for current day has been exceeded.", DailyLimitExceeded),
        ("Invalid API access key supplied", KeyRejected),
        ("No API access key supplied", KeyRejected),
        ("No API access permitted", KeyRejected),
        ("Invalid parameter provided", RequestRejected),
        ("Maximum number of rt identifiers exceeded", RequestRejected),
        ("A message nobody has seen before", RequestRejected),
    ],
)
def test_a_message_that_wont_change_on_retry_stops_the_call_naming_its_exception(msg, stops_with):
    # The message is kept, so a new one can be added to the client.
    attempt = parsed(bus("1", "22"), errors=[ErrorEntry(msg=msg, about=None)])

    assert classify(attempt, requested=("22",)) == Stop(error=stops_with, message=msg)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(IdResult(status="done", records=(bus("1", "22"),), dropped=0), True, id="done"),
        pytest.param(IdResult(status="empty", records=(), dropped=0), True, id="empty"),
        pytest.param(IdResult(status="pending", records=(bus("1", "22"),), dropped=1), True, id="pending with records"),
        pytest.param(IdResult(status="pending", records=(), dropped=0), False, id="pending with nothing"),
    ],
)
def test_an_id_is_answered_unless_it_is_pending_with_no_records(result, expected):
    assert answered(result) is expected
