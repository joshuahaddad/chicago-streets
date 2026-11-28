"""Shared test setup: paths, and the Bus Tracker records and bodies more than one test file builds."""

import json
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "bus_tracker"

# Our own clock at the poll, in UTC. 20 November 2026 is CST, UTC-6.
POLLED_AT = datetime(2026, 11, 20, 14, 16, 0)

# An override of None removes a field; JSON_NULL sends it as a JSON null.
JSON_NULL = object()

# CTA's messages as it sends them, pinned here rather than read from the client.
NO_DATA = "No data found for parameter"  # As CTA sends it; the guide prints "parameter(s)".
SERVER_ERROR = "Internal server error - Unable to complete request at this time"


def vehicle(**overrides):
    """One vehicle as the v3 JSON sends it (types as in the guide's example, p.12), with fields overridden."""
    record = {
        "vid": "8123",
        "tmstmp": "20261120 08:15:30",
        "lat": "41.88",
        "lon": "-87.63",
        "hdg": "358",
        "pid": 5432,
        "rt": "22",
        "des": "Howard",
        "pdist": 12400,
        "dly": False,
        "spd": 14,
        "tatripid": "1001",
        "tablockid": "22 -701",
        "origtatripno": "260001",
        "zone": "",
        "mode": 1,
        "psgld": "HALF_EMPTY",
        "stst": 29700,
        "stsd": "2026-11-20",
    }
    record.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in record.items() if v is not None}


def body(*vehicles, errors=()):
    response = {}
    if vehicles:
        response["vehicle"] = list(vehicles)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()


def prediction(**overrides):
    """One prediction as CTA sends it with unixTime=true: times as millisecond strings, as recorded 2026-11-28."""
    record = {
        "tmstmp": "1795891271000",  # 2026-11-28 18:41:11 UTC
        "typ": "A",
        "stpnm": "Example & First",
        "stpid": "9101",
        "vid": "9001",
        "dstp": 300,
        "rt": "22",
        "rtdd": "22",
        "rtdir": "Southbound",
        "des": "Example Terminal",
        "prdtm": "1795891310000",  # 2026-11-28 18:41:50 UTC
        "tablockid": "22 -901",
        "tatripid": "100001",
        "origtatripno": "200001",
        "dly": False,
        "dyn": 0,
        "prdctdn": "DUE",
        "zone": "",
        "psgld": "",
        "stst": 40001,
        "stsd": "2026-11-28",
        "flagstop": 0,
    }
    record.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in record.items() if v is not None}


def prediction_body(*predictions, errors=()):
    response = {}
    if predictions:
        response["prd"] = list(predictions)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()
