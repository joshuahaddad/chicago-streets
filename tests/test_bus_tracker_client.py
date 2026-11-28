"""Tests for chicago_streets.ingest.bus_tracker.client: classifying attempts, retrying, and merging by ID."""

import traceback
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from chicago_streets.ingest.bus_tracker.client import (
    CTABusAPI,
    IdResult,
    RetrySettings,
    classify,
    read_key,
    utc_now,
)
from chicago_streets.ingest.bus_tracker.errors import (
    BusTrackerError,
    BusTrackerUnavailable,
    DailyLimitExceeded,
    KeyRejected,
    RequestRejected,
)
from chicago_streets.ingest.bus_tracker.parse import ErrorEntry, Parsed, Vehicle

NO_DATA = "No data found for parameter"  # As CTA sends it; the guide prints "parameter(s)".
SERVER_ERROR = "Internal server error - Unable to complete request at this time"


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


def test_a_server_error_naming_no_route_leaves_every_route_pending():
    attempt = parsed(bus("1", "22"), errors=[ErrorEntry(msg=SERVER_ERROR, about=None)])

    outcome = classify(attempt, requested=("22", "36"))

    assert {rt: r.status for rt, r in outcome.items()} == {"22": "pending", "36": "pending"}
    assert outcome["22"].records == (bus("1", "22"),)


def test_a_dropped_record_with_no_route_leaves_every_route_pending():
    outcome = classify(parsed(bus("1", "22"), dropped=[None]), requested=("22", "36"))

    assert {rt: r.status for rt, r in outcome.items()} == {"22": "pending", "36": "pending"}


@pytest.mark.parametrize(
    ("msg", "raised"),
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
def test_a_message_that_wont_change_on_retry_raises_at_once(msg, raised):
    attempt = parsed(bus("1", "22"), errors=[ErrorEntry(msg=msg, about=None)])

    with pytest.raises(raised):
        classify(attempt, requested=("22",))


def test_request_rejected_carries_the_message_so_it_can_be_added():
    with pytest.raises(RequestRejected, match="A message nobody has seen before"):
        unknown = ErrorEntry(msg="A message nobody has seen before", about="22")
        classify(parsed(errors=[unknown]), requested=("22",))


# --- The client: httpx with a scripted transport, a fake clock, and no real sleeping. ---

KEY = "fake-key"  # Not a real key: low entropy, so gitleaks rightly ignores it.


def vehicle_json(vid, rt):
    return {
        "vid": vid,
        "tmstmp": "20261120 08:15:30",
        "lat": "41.88",
        "lon": "-87.63",
        "hdg": "358",
        "pid": 5432,
        "rt": rt,
        "des": "Howard",
        "pdist": 12400,
        "dly": False,
        "spd": 14,
        "tatripid": "1001",
        "tablockid": "22 -701",
        "origtatripno": "260001",
        "zone": "",
        "mode": 1,
        "psgld": "EMPTY",
    }


def answer(*vehicles, errors=()):
    response = {}
    if vehicles:
        response["vehicle"] = [vehicle_json(vid, rt) for vid, rt in vehicles]
    if errors:
        response["error"] = [{"msg": msg, **({"rt": rt} if rt else {})} for msg, rt in errors]
    return httpx.Response(200, json={"bustime-response": response})


class Clock:
    """A monotonic clock that only moves when the client sleeps or a request takes time."""

    def __init__(self):
        self.t = 0.0
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class Script:
    """A transport that answers each request with the next scripted response, recording what was asked."""

    def __init__(self, clock, *responses):
        self.clock = clock
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        step = self.responses.pop(0)
        if isinstance(step, Exception):
            self.clock.t += 5.0  # a timeout uses the whole timeout
            raise step
        return step

    def routes_asked(self):
        return [r.url.params["rt"] for r in self.requests]


def api(script, clock, **settings):
    http = httpx.Client(transport=httpx.MockTransport(script))
    return CTABusAPI(
        http=http,
        key=KEY,
        settings=RetrySettings(**settings),
        now=lambda: datetime(2026, 11, 20, 14, 16, 0),
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )


def test_a_call_that_works_first_time_asks_once_with_every_parameter():
    clock = Clock()
    script = Script(clock, answer(("1", "22"), ("2", "36")))

    result = api(script, clock).get_vehicles(("22", "36"))

    (request,) = script.requests
    assert str(request.url).startswith("https://www.ctabustracker.com/bustime/api/v3/getvehicles?")
    assert dict(request.url.params) == {"key": KEY, "rt": "22,36", "format": "json", "tmres": "s"}
    assert [v.vid for v in result.vehicles] == ["1", "2"]
    assert (result.empty_routes, result.failed_routes, result.dropped) == ((), (), 0)
    assert len(result.raw) == 1


def test_only_pending_routes_are_asked_again_and_the_results_merge():
    clock = Clock()
    script = Script(
        clock,
        answer(("1", "22"), errors=[(SERVER_ERROR, "36"), (NO_DATA, "8")]),
        answer(("2", "36")),
    )

    result = api(script, clock).get_vehicles(("22", "36", "8"))

    assert script.routes_asked() == ["22,36,8", "36"]
    assert sorted(v.vid for v in result.vehicles) == ["1", "2"]
    assert (result.empty_routes, result.failed_routes) == (("8",), ())
    assert len(result.raw) == 2


def test_a_retried_route_replaces_its_earlier_vehicles_rather_than_duplicating_them():
    clock = Clock()
    bad = vehicle_json("3", "36") | {"lat": "north"}
    first = httpx.Response(200, json={"bustime-response": {"vehicle": [vehicle_json("2", "36"), bad]}})
    script = Script(clock, first, answer(("2", "36"), ("3", "36")))

    result = api(script, clock).get_vehicles(("36",))

    assert sorted(v.vid for v in result.vehicles) == ["2", "3"]
    assert result.dropped == 0


def test_the_waits_follow_the_schedule():
    clock = Clock()
    timeout = httpx.ConnectTimeout("timed out")
    script = Script(clock, timeout, timeout, timeout, answer(("1", "22")))

    api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert clock.slept == [1.0, 2.0, 4.0]


def test_a_route_still_failing_when_attempts_run_out_is_listed_and_the_rest_returned():
    clock = Clock()
    still_down = answer(errors=[(SERVER_ERROR, "36")])
    script = Script(clock, answer(("1", "22"), errors=[(SERVER_ERROR, "36")]), still_down, still_down, still_down)

    result = api(script, clock, deadline=60.0).get_vehicles(("22", "36"))

    assert [v.vid for v in result.vehicles] == ["1"]
    assert result.failed_routes == ("36",)
    assert len(script.requests) == 4


def test_no_route_succeeding_raises_unavailable_with_the_bodies_received():
    clock = Clock()
    down = httpx.Response(503, content=b"<html>503</html>")
    script = Script(clock, down, httpx.ReadTimeout("timed out"), down, down)

    with pytest.raises(BusTrackerUnavailable) as raised:
        api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert (raised.value.param, raised.value.ids) == ("rt", ("22",))
    assert raised.value.attempts == 4
    assert raised.value.raw == (b"<html>503</html>", b"<html>503</html>", b"<html>503</html>")


def test_the_deadline_stops_retrying_before_the_next_poll():
    clock = Clock()
    timeout = httpx.ReadTimeout("timed out")
    script = Script(clock, timeout, timeout, timeout, timeout)

    with pytest.raises(BusTrackerUnavailable):
        api(script, clock, timeout=5.0, deadline=12.0).get_vehicles(("22",))

    # 5 s timeout, wait 1 s, 5 s timeout: 11 s. A 2 s wait would pass 12 s, so no third attempt.
    assert len(script.requests) == 2
    assert clock.t <= 12.0


def test_each_attempts_timeout_is_cut_to_the_time_left():
    clock = Clock()
    seen = []

    def slow(request):
        seen.append(request.extensions["timeout"]["read"])
        clock.t += 9.0
        raise httpx.ReadTimeout("timed out")

    http = httpx.Client(transport=httpx.MockTransport(slow))
    client = CTABusAPI(
        http=http,
        key=KEY,
        settings=RetrySettings(timeout=5.0, waits=(0.0, 1.0), deadline=12.0),
        now=lambda: datetime(2026, 11, 20, 14, 16, 0),
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    with pytest.raises(BusTrackerUnavailable):
        client.get_vehicles(("22",))

    assert seen == [5.0, 2.0]  # 12 s deadline - 9 s used - 1 s waited


def test_a_malformed_body_is_retried():
    clock = Clock()
    script = Script(clock, httpx.Response(200, content=b"<html>proxy error</html>"), answer(("1", "22")))

    result = api(script, clock).get_vehicles(("22",))

    assert [v.vid for v in result.vehicles] == ["1"]


@pytest.mark.parametrize(
    ("response", "raised"),
    [
        (answer(errors=[("Transaction limit for current day has been exceeded.", None)]), DailyLimitExceeded),
        (answer(errors=[("Invalid API access key supplied", None)]), KeyRejected),
        (answer(errors=[("Invalid parameter provided", "22")]), RequestRejected),
        (httpx.Response(404), RequestRejected),
    ],
)
def test_a_final_answer_raises_without_retrying(response, raised):
    clock = Clock()
    script = Script(clock, response)

    with pytest.raises(raised):
        api(script, clock).get_vehicles(("22",))

    assert len(script.requests) == 1


def test_too_many_or_no_routes_is_refused_before_any_request():
    clock = Clock()
    script = Script(clock)

    with pytest.raises(ValueError, match="rt"):
        api(script, clock).get_vehicles(tuple(str(n) for n in range(11)))
    with pytest.raises(ValueError, match="rt"):
        api(script, clock).get_vehicles(())
    assert script.requests == []


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("connect failed: https://www.ctabustracker.com/bustime/api/v3/getvehicles?key=" + KEY)],
)
def test_the_key_never_appears_in_an_exception(failure):
    clock = Clock()
    script = Script(clock, failure, failure, failure, failure)

    with pytest.raises(BusTrackerUnavailable) as raised:
        api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert KEY not in "".join(traceback.format_exception(raised.value))


def test_the_key_is_read_from_the_file_the_environment_names(tmp_path):
    key_file = tmp_path / "bus-tracker.key"
    key_file.write_text(KEY + "\n")

    assert read_key({"CTA_BUS_TRACKER_KEY_FILE": str(key_file)}) == KEY


def test_a_missing_key_setting_names_the_variable_not_a_value():
    with pytest.raises(BusTrackerError, match="CTA_BUS_TRACKER_KEY_FILE"):
        read_key({})


def test_our_clock_is_timezone_naive_utc():
    before = datetime.now(UTC).replace(tzinfo=None)
    now = utc_now()

    assert now.tzinfo is None
    assert before <= now <= datetime.now(UTC).replace(tzinfo=None)


# --- Recorded responses (tests/fixtures/bus_tracker/README.md) ---

FIXTURES = Path(__file__).parent / "fixtures" / "bus_tracker"


def recorded(name):
    return httpx.Response(200, content=(FIXTURES / f"{name}.json").read_bytes())


def test_a_recorded_route_with_no_service_and_one_that_doesnt_exist_both_come_back_empty():
    clock = Clock()
    script = Script(clock, recorded("vehicles_22_1_888"))

    result = api(script, clock).get_vehicles(("22", "1", "888"))

    assert len(result.vehicles) == 3
    assert set(result.empty_routes) == {"1", "888"}
    assert result.failed_routes == ()
    assert len(script.requests) == 1


def test_a_recorded_bad_key_raises_key_rejected():
    clock = Clock()

    with pytest.raises(KeyRejected):
        api(Script(clock, recorded("vehicles_bad_key")), clock).get_vehicles(("22",))


# --- getpredictions: the same loop, keyed by stop or by vehicle ---


def prediction_json(stpid, vid):
    return {
        "tmstmp": "1795891271000",
        "typ": "A",
        "stpnm": "Example & First",
        "stpid": stpid,
        "vid": vid,
        "dstp": 300,
        "rt": "22",
        "rtdd": "22",
        "rtdir": "Southbound",
        "des": "Example Terminal",
        "prdtm": "1795891310000",
        "tablockid": "22 -901",
        "tatripid": "100001",
        "origtatripno": "200001",
        "dly": False,
        "dyn": 0,
        "prdctdn": "DUE",
        "zone": "",
        "psgld": "",
        "flagstop": 0,
    }


def predictions_answer(*predictions, errors=()):
    response = {}
    if predictions:
        response["prd"] = [prediction_json(stpid, vid) for stpid, vid in predictions]
    if errors:
        response["error"] = [{"msg": msg, **about} for msg, about in errors]
    return httpx.Response(200, json={"bustime-response": response})


def test_predictions_by_stop_ask_by_stpid_in_unix_time():
    clock = Clock()
    script = Script(clock, recorded("predictions_9101_999999"))

    result = api(script, clock).get_predictions_by_stop(("9101", "999999"))

    (request,) = script.requests
    assert str(request.url).startswith("https://www.ctabustracker.com/bustime/api/v3/getpredictions?")
    assert dict(request.url.params) == {
        "key": KEY,
        "stpid": "9101,999999",
        "format": "json",
        "tmres": "s",
        "unixTime": "true",
    }
    assert [(p.stpid, p.prdctdn) for p in result.predictions] == [("9101", "DUE"), ("9101", "11")]
    assert (result.empty, result.failed, result.dropped) == (("999999",), (), 0)
    assert len(result.raw) == 1


def test_predictions_by_vehicle_ask_by_vid():
    clock = Clock()
    script = Script(clock, recorded("predictions_vid_9001_99999"))

    result = api(script, clock).get_predictions_by_vehicle(("9001", "99999"))

    assert script.requests[0].url.params["vid"] == "9001,99999"
    assert "stpid" not in script.requests[0].url.params
    assert [p.stpid for p in result.predictions] == ["9101", "9102", "9103"]
    assert (result.empty, result.failed) == (("99999",), ())


def test_only_pending_stops_are_asked_again_and_the_results_merge():
    clock = Clock()
    script = Script(
        clock,
        predictions_answer(("9101", "9001"), errors=[(SERVER_ERROR, {"stpid": "9102"})]),
        predictions_answer(("9102", "9002")),
    )

    result = api(script, clock).get_predictions_by_stop(("9101", "9102"))

    assert [r.url.params["stpid"] for r in script.requests] == ["9101,9102", "9102"]
    assert [p.stpid for p in result.predictions] == ["9101", "9102"]
    assert result.failed == ()


def test_a_malformed_prediction_retries_the_vehicle_it_belongs_to():
    clock = Clock()
    bad = prediction_json("9102", "9002") | {"prdtm": "soon"}
    first = httpx.Response(200, json={"bustime-response": {"prd": [prediction_json("9101", "9001"), bad]}})
    script = Script(clock, first, predictions_answer(("9102", "9002")))

    result = api(script, clock).get_predictions_by_vehicle(("9001", "9002"))

    assert [r.url.params["vid"] for r in script.requests] == ["9001,9002", "9002"]
    assert [p.vid for p in result.predictions] == ["9001", "9002"]
    assert result.dropped == 0


def test_no_stop_succeeding_raises_unavailable_naming_the_stops():
    clock = Clock()
    down = httpx.Response(503)
    script = Script(clock, down, down, down, down)

    with pytest.raises(BusTrackerUnavailable, match="stpid") as raised:
        api(script, clock, deadline=60.0).get_predictions_by_stop(("9101",))

    assert (raised.value.param, raised.value.ids) == ("stpid", ("9101",))


def test_too_many_or_no_stops_or_vehicles_is_refused_before_any_request():
    clock = Clock()
    script = Script(clock)
    eleven = tuple(str(n) for n in range(11))

    with pytest.raises(ValueError, match="stpid"):
        api(script, clock).get_predictions_by_stop(eleven)
    with pytest.raises(ValueError, match="vid"):
        api(script, clock).get_predictions_by_vehicle(())
    assert script.requests == []
