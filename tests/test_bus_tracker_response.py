"""Tests for chicago_streets.ingest.bus_tracker.response: reading any body against the ID the call asked by."""

import json

import pytest
from conftest import JSON_NULL, POLLED_AT, body, prediction, prediction_body, vehicle

from chicago_streets.errors import ChicagoStreetsError
from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.predictions import parse_predictions
from chicago_streets.ingest.bus_tracker.response import ErrorEntry
from chicago_streets.ingest.bus_tracker.vehicles import parse_vehicles


def test_every_vehicle_dropped_is_told_apart_from_none_sent():
    # A format change drops everything; at 2am nothing is sent. Only `dropped_ids` tells them apart.
    all_bad = parse_vehicles(body(vehicle(tmstmp="bad"), vehicle(tmstmp="bad")), polled_at=POLLED_AT)
    none_sent = parse_vehicles(body(), polled_at=POLLED_AT)

    assert (all_bad.records, all_bad.dropped_ids) == ((), ("22", "22"))
    assert (none_sent.records, none_sent.dropped_ids) == ((), ())


def test_a_dropped_record_whose_route_cant_be_read_names_no_route():
    result = parse_vehicles(body(vehicle(rt=JSON_NULL)), polled_at=POLLED_AT)

    assert result.dropped_ids == (None,)


def test_a_vehicle_entry_that_isnt_an_object_is_dropped_with_no_route():
    raw = json.dumps({"bustime-response": {"vehicle": ["not a vehicle"]}}).encode()

    assert parse_vehicles(raw, polled_at=POLLED_AT).dropped_ids == (None,)


def test_each_record_is_counted_under_the_id_the_call_asked_by():
    two_stops = prediction_body(prediction(stpid="9101", vid="9001"), prediction(stpid="9102", vid="9001"))

    assert parse_predictions(two_stops, by="stpid").ids == ("9101", "9102")
    assert parse_predictions(two_stops, by="vid").ids == ("9001", "9001")
    assert parse_vehicles(body(vehicle(rt="22"), vehicle(rt="X9")), polled_at=POLLED_AT).ids == ("22", "X9")


def test_error_entries_come_back_beside_the_vehicles():
    no_data = {"rt": "8", "msg": "No data found for parameter(s)"}
    result = parse_vehicles(body(vehicle(rt="22"), errors=[no_data]), polled_at=POLLED_AT)

    assert [v.rt for v in result.records] == ["22"]
    assert result.errors == (ErrorEntry(msg="No data found for parameter(s)", about="8"),)


def test_an_error_about_the_whole_request_names_no_route():
    result = parse_vehicles(body(errors=[{"msg": "Invalid API access key supplied"}]), polled_at=POLLED_AT)

    assert result.errors == (ErrorEntry(msg="Invalid API access key supplied", about=None),)
    assert result.records == ()


@pytest.mark.parametrize(("by", "about"), [("stpid", "999999"), ("vid", None)])
def test_an_error_is_about_the_id_named_by_the_field_the_call_asked_by(by, about):
    errors = [{"stpid": "999999", "msg": "No data found for parameter"}]
    result = parse_predictions(prediction_body(errors=errors), by=by)

    assert result.errors == (ErrorEntry(msg="No data found for parameter", about=about),)


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"<html>502 Bad Gateway</html>", id="not JSON"),
        pytest.param(b'{"something-else": {}}', id="no bustime-response"),
        pytest.param(b'{"bustime-response": []}', id="a bustime-response that isn't an object"),
        pytest.param(body(errors=[{"rt": "8"}]), id="an error entry with no msg"),
    ],
)
def test_a_body_that_isnt_a_bus_tracker_response_is_malformed(raw):
    with pytest.raises(MalformedResponse):
        parse_vehicles(raw, polled_at=POLLED_AT)


def test_malformed_response_shares_the_package_base_class():
    assert issubclass(MalformedResponse, ChicagoStreetsError)
