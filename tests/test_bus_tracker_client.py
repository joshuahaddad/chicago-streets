"""Tests for chicago_streets.ingest.bus_tracker.client: the HTTP calls, retrying, and merging by ID."""

import json
import traceback
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import FIXTURES, NO_DATA, SERVER_ERROR

from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker import client as client_module
from chicago_streets.ingest.bus_tracker.client import CTABusAPI, read_key
from chicago_streets.ingest.bus_tracker.errors import (
    BusTrackerError,
    BusTrackerUnavailable,
    CallError,
    DailyLimitExceeded,
    KeyRejected,
    RequestRejected,
    UnhandledError,
)
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.utils import utc_now

KEY = "fake-key"  # Not a real key: low entropy, so gitleaks rightly ignores it.
START = datetime(2026, 11, 20, 14, 16, 0)  # Our wall clock when the fake monotonic clock reads 0.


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
    """A clock that only moves when the client sleeps or a request takes time. `now` is the same clock as UTC."""

    def __init__(self, start=START):
        self.start = start
        self.t = 0.0
        self.slept = []

    def monotonic(self):
        return self.t

    def now(self):
        return self.start + timedelta(seconds=self.t)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class Script:
    """A transport that answers each request with the next scripted response, recording what was asked."""

    def __init__(self, clock, *responses):
        self.clock = clock
        self.responses = list(responses)
        self.requests = []
        self.sent = {}

    def __call__(self, request):
        self.requests.append(request)
        step = self.responses.pop(0)
        if isinstance(step, Exception):
            self.clock.t += 5.0  # a timeout uses the whole timeout
            raise step
        self.sent[len(self.requests) - 1] = step
        return step

    def routes_asked(self):
        return [r.url.params["rt"] for r in self.requests]


def request_body(script, n):
    """The body the script answered its nth request with."""
    return script.sent[n].content


def api(script, clock, **settings):
    http = httpx.Client(transport=httpx.MockTransport(script))
    return CTABusAPI(
        http=http,
        key=KEY,
        settings=RetrySettings(**settings),
        now=clock.now,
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
    assert result.records == (
        RequestRecord(
            request=RequestArgs(call="getvehicles", params={"rt": "22,36", "format": "json", "tmres": "s"}),
            raw=request_body(script, 0),
            http_status=200,
            error=None,
            request_start_time=START,
            request_end_time=START,
            parsed=tuple(result.vehicles),
        ),
    )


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
    assert [r.request.params["rt"] for r in result.records] == ["22,36,8", "36"]


def test_a_retried_route_replaces_its_earlier_vehicles_rather_than_duplicating_them():
    clock = Clock()
    bad = vehicle_json("3", "36") | {"lat": "north"}
    first = httpx.Response(200, json={"bustime-response": {"vehicle": [vehicle_json("2", "36"), bad]}})
    script = Script(clock, first, answer(("2", "36"), ("3", "36")))

    result = api(script, clock).get_vehicles(("36",))

    assert sorted(v.vid for v in result.vehicles) == ["2", "3"]
    assert result.dropped == 0


def test_each_request_record_carries_the_vehicles_its_body_parsed():
    # Design note 0004: the stream entry is the request's record, parsed once in the client (#4).
    clock = Clock()
    bad = vehicle_json("3", "36") | {"lat": "north"}
    first = httpx.Response(200, json={"bustime-response": {"vehicle": [vehicle_json("2", "36"), bad]}})
    script = Script(clock, first, answer(("2", "36"), ("3", "36")))

    result = api(script, clock).get_vehicles(("36",))

    assert [[v.vid for v in r.parsed] for r in result.records] == [["2"], ["2", "3"]]


def test_vehicles_parsed_before_a_final_answer_are_kept_on_their_records():
    clock = Clock()
    limit = answer(errors=[("Transaction limit for current day has been exceeded.", None)])
    script = Script(clock, answer(("1", "22"), errors=[(SERVER_ERROR, "36")]), limit)

    with pytest.raises(DailyLimitExceeded) as stopped:
        api(script, clock, deadline=60.0).get_vehicles(("22", "36"))

    assert [[v.vid for v in r.parsed] for r in stopped.value.records] == [["1"], []]


def test_a_body_that_stops_the_call_keeps_the_vehicles_it_also_held():
    clock = Clock()
    script = Script(clock, answer(("1", "22"), errors=[("Invalid parameter provided", "36")]))

    with pytest.raises(RequestRejected) as stopped:
        api(script, clock).get_vehicles(("22", "36"))

    assert [[v.vid for v in r.parsed] for r in stopped.value.records] == [["1"]]


def test_a_request_with_no_bus_tracker_body_carries_nothing_parsed():
    clock = Clock()
    proxy_error = httpx.Response(200, content=b"<html>proxy error</html>")
    script = Script(clock, httpx.ReadTimeout("timed out"), httpx.Response(503), proxy_error, answer(("1", "22")))

    result = api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert [r.parsed for r in result.records[:3]] == [(), (), ()]


def test_the_waits_follow_the_schedule():
    clock = Clock()
    timeout = httpx.ConnectTimeout("timed out")
    script = Script(clock, timeout, timeout, timeout, answer(("1", "22")))

    api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert clock.slept == [1.0, 2.0, 4.0]


def test_a_throttled_call_backs_off_before_asking_again():
    clock = Clock()
    throttled = httpx.Response(429)
    script = Script(clock, throttled, throttled, answer(("1", "22")))

    result = api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert clock.slept == [1.0, 2.0]
    assert [v.vid for v in result.vehicles] == ["1"]
    assert [r.http_status for r in result.records] == [429, 429, 200]


def test_every_request_sent_gets_a_record_timeouts_included():
    # Design note 0002: N requests sent, N records. The poller counts them against the daily budget.
    clock = Clock()
    down = httpx.Response(503, content=b"<html>503</html>")
    script = Script(clock, httpx.ReadTimeout("timed out"), down, answer(("1", "22")))

    result = api(script, clock, deadline=60.0).get_vehicles(("22",))

    timeout, unavailable, ok = result.records
    assert (timeout.raw, timeout.http_status, timeout.error) == (None, None, "Transient")
    assert (timeout.request_start_time, timeout.request_end_time) == (START, START + timedelta(seconds=5))
    assert (unavailable.raw, unavailable.http_status, unavailable.error) == (b"<html>503</html>", 503, "Transient")
    assert (ok.raw, ok.http_status, ok.error) == (request_body(script, 2), 200, None)
    assert len(script.requests) == 3


def test_a_route_still_failing_when_attempts_run_out_is_listed_and_the_rest_returned():
    clock = Clock()
    still_down = answer(errors=[(SERVER_ERROR, "36")])
    script = Script(clock, answer(("1", "22"), errors=[(SERVER_ERROR, "36")]), still_down, still_down, still_down)

    result = api(script, clock, deadline=60.0).get_vehicles(("22", "36"))

    assert [v.vid for v in result.vehicles] == ["1"]
    assert result.failed_routes == ("36",)
    assert len(script.requests) == len(result.records) == 4


def test_a_route_still_dropping_a_record_returns_its_valid_vehicles_even_alone():
    # Design note 0002: retry a malformed record, then keep the valid records and drop the malformed ones.
    clock = Clock()
    bad = vehicle_json("3", "22") | {"lat": "north"}
    each_time = httpx.Response(200, json={"bustime-response": {"vehicle": [vehicle_json("1", "22"), bad]}})
    script = Script(clock, each_time, each_time, each_time, each_time)

    result = api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert [v.vid for v in result.vehicles] == ["1"]
    assert (result.dropped, result.failed_routes) == (1, ("22",))
    assert len(script.requests) == 4


def test_a_route_with_only_server_errors_is_no_answer_and_raises_unavailable():
    clock = Clock()
    down = answer(errors=[(SERVER_ERROR, "22")])
    script = Script(clock, down, down, down, down)

    with pytest.raises(BusTrackerUnavailable):
        api(script, clock, deadline=60.0).get_vehicles(("22",))


def test_no_route_succeeding_raises_unavailable_with_a_record_for_every_request():
    clock = Clock()
    down = httpx.Response(503, content=b"<html>503</html>")
    script = Script(clock, down, httpx.ReadTimeout("timed out"), down, down)

    with pytest.raises(BusTrackerUnavailable) as raised:
        api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert (raised.value.param, raised.value.ids) == ("rt", ("22",))
    assert isinstance(raised.value, CallError)
    assert [(r.raw, r.http_status) for r in raised.value.records] == [
        (b"<html>503</html>", 503),
        (None, None),
        (b"<html>503</html>", 503),
        (b"<html>503</html>", 503),
    ]


def test_the_deadline_stops_retrying_before_the_next_poll():
    clock = Clock()
    timeout = httpx.ReadTimeout("timed out")
    script = Script(clock, timeout, timeout, timeout, timeout)

    with pytest.raises(BusTrackerUnavailable) as raised:
        api(script, clock, timeout=5.0, deadline=12.0).get_vehicles(("22",))

    # 5 s timeout, wait 1 s, 5 s timeout: 11 s. A 2 s wait would pass 12 s, so no third attempt.
    assert len(script.requests) == len(raised.value.records) == 2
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
        settings=RetrySettings(timeout=5.0, attempts=2, deadline=12.0),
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
def test_a_final_answer_stops_at_once_carrying_its_record(response, raised):
    clock = Clock()
    script = Script(clock, response)

    with pytest.raises(raised) as stopped:
        api(script, clock).get_vehicles(("22",))

    assert isinstance(stopped.value, CallError)
    assert len(script.requests) == 1
    (record,) = stopped.value.records
    assert (record.http_status, record.error) == (response.status_code, raised.__name__)


def test_a_final_answer_after_retries_carries_every_record_so_far():
    clock = Clock()
    limit = answer(errors=[("Transaction limit for current day has been exceeded.", None)])
    script = Script(clock, httpx.ReadTimeout("timed out"), httpx.Response(503), limit, answer(("1", "22")))

    with pytest.raises(DailyLimitExceeded) as stopped:
        api(script, clock, deadline=60.0).get_vehicles(("22",))

    assert [r.error for r in stopped.value.records] == ["Transient", "Transient", "DailyLimitExceeded"]
    assert len(script.requests) == 3  # The fourth answer is never asked for.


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


def test_a_report_made_during_the_request_is_read_against_the_requests_end_in_the_repeated_hour():
    # Design note 0002: polled_at is the request's end time. On 2026-11-01, 01:00-02:00 Chicago time
    # happens twice; this request is in the second pass (CST, UTC-6), from 07:30:00 to 07:30:03 UTC.
    # The bus reports at 01:30:02 local while the request is in flight. Against the start, 07:30:00, the
    # rule would take the first pass's reading, 06:30:02: an hour early.
    clock = Clock(start=datetime(2026, 11, 1, 7, 30, 0))

    def answers_after_3_seconds(request):
        clock.t += 3.0
        report = vehicle_json("1", "22") | {"tmstmp": "20261101 01:30:02"}
        return httpx.Response(200, json={"bustime-response": {"vehicle": [report]}})

    http = httpx.Client(transport=httpx.MockTransport(answers_after_3_seconds))
    client = CTABusAPI(
        http=http, key=KEY, settings=RetrySettings(), now=clock.now, monotonic=clock.monotonic, sleep=clock.sleep
    )

    result = client.get_vehicles(("22",))

    (vehicle,) = result.vehicles
    (record,) = result.records
    assert record.request_end_time == datetime(2026, 11, 1, 7, 30, 3)
    assert vehicle.tmstmp == datetime(2026, 11, 1, 7, 30, 2)


BUG_MESSAGE = "a message the client must not keep"


def test_an_unexpected_exception_stops_the_call_as_unhandled_error_without_its_message(monkeypatch):
    def broken_parser(body, polled_at):
        raise KeyError(BUG_MESSAGE)

    monkeypatch.setattr(client_module, "parse_vehicles", broken_parser)
    clock = Clock()
    script = Script(clock, httpx.Response(503), answer(("1", "22")))

    with pytest.raises(UnhandledError) as stopped:
        api(script, clock, deadline=60.0).get_vehicles(("22",))

    err = stopped.value
    assert isinstance(err, CallError)
    assert len(script.requests) == 2  # A bug isn't retried.
    assert [(r.http_status, r.error) for r in err.records] == [(503, "Transient"), (200, "UnhandledError")]
    assert err.original == "KeyError"
    assert any("broken_parser" in frame for frame in err.frames)  # The frames say where it failed.
    assert BUG_MESSAGE not in "".join(traceback.format_exception(err))
    assert (err.__cause__, err.__suppress_context__) == (None, True)


def test_the_key_never_appears_in_an_unhandled_error_or_its_records():
    # httpx.InvalidURL isn't an httpx.HTTPError, so _fetch doesn't turn it into a retry.
    failure = httpx.InvalidURL("bad URL: https://www.ctabustracker.com/bustime/api/v3/getvehicles?key=" + KEY)
    clock = Clock()
    script = Script(clock, failure)

    with pytest.raises(UnhandledError) as stopped:
        api(script, clock).get_vehicles(("22",))

    (record,) = stopped.value.records
    assert (record.raw, record.http_status, record.error) == (None, None, "UnhandledError")
    assert KEY not in "".join(traceback.format_exception(stopped.value))
    assert KEY not in repr(stopped.value.records)


def test_the_key_is_read_from_the_file_the_environment_names(tmp_path):
    key_file = tmp_path / "bus-tracker.key"
    key_file.write_text(KEY + "\n")

    assert read_key({"CTA_BUS_TRACKER_KEY_FILE": str(key_file)}) == KEY


def test_a_missing_key_setting_is_a_configuration_error_naming_the_variable():
    with pytest.raises(ConfigurationError, match="CTA_BUS_TRACKER_KEY_FILE") as raised:
        read_key({})

    assert not isinstance(raised.value, BusTrackerError)  # Raised before any request: nothing Bus Tracker said.


def test_our_clock_is_timezone_naive_utc():
    before = datetime.now(UTC).replace(tzinfo=None)
    now = utc_now()

    assert now.tzinfo is None
    assert before <= now <= datetime.now(UTC).replace(tzinfo=None)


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
    assert [r.request for r in result.records] == [
        RequestArgs(
            call="getpredictions",
            params={"stpid": "9101,999999", "unixTime": "true", "format": "json", "tmres": "s"},
        )
    ]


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


# --- getpatterns: the same loop, keyed by pid ---


def test_patterns_ask_by_pid():
    clock = Clock()
    script = Script(clock, recorded("patterns_9001_99999999"))

    result = api(script, clock).get_patterns(("9001", "99999999"))

    (request,) = script.requests
    assert str(request.url).startswith("https://www.ctabustracker.com/bustime/api/v3/getpatterns?")
    assert dict(request.url.params) == {"key": KEY, "pid": "9001,99999999", "format": "json", "tmres": "s"}
    assert [p.pid for p in result.patterns] == [9001]
    assert (result.empty, result.failed, result.dropped, len(result.records)) == (("99999999",), (), 0, 1)


def test_a_pattern_with_a_malformed_point_is_asked_for_again():
    clock = Clock()
    good = json.loads((FIXTURES / "patterns_9001_99999999.json").read_bytes())["bustime-response"]["ptr"][0]
    broken = json.loads(json.dumps(good))
    del broken["pt"][3]["pdist"]  # a stop with no distance
    script = Script(
        clock,
        httpx.Response(200, json={"bustime-response": {"ptr": [broken]}}),
        httpx.Response(200, json={"bustime-response": {"ptr": [good]}}),
    )

    result = api(script, clock).get_patterns(("9001",))

    assert [r.url.params["pid"] for r in script.requests] == ["9001", "9001"]
    assert [len(p.points) for p in result.patterns] == [6]
    assert result.dropped == 0


def test_too_many_or_no_pids_is_refused_before_any_request():
    clock = Clock()
    script = Script(clock)

    with pytest.raises(ValueError, match="pid"):
        api(script, clock).get_patterns(tuple(str(n) for n in range(11)))
    with pytest.raises(ValueError, match="pid"):
        api(script, clock).get_patterns(())
    assert script.requests == []
