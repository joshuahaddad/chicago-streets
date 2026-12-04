"""Shared test setup: paths, the Bus Tracker records and bodies more than one test file builds, Postgres and Redis."""

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import parse_vehicles
from chicago_streets.ingest.writer import PolledRequest

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "bus_tracker"

# The Postgres the design names (note 0004). Tests run against a real one, never a mock (#4).
POSTGRES_IMAGE = "postgres:18"
REDIS_IMAGE = "redis:8"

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


# The optional vehicle fields the default leaves out, so a vehicle built with these has no field None.
EVERY_FIELD = {
    "srvtmstmp": "20261120 08:15:31",
    "zone": "Z1",
    "stopid": "1234",
    "stopstatus": 1,
    "timepointid": 5,
    "sequence": 7,
    "gtfsseq": 8,
    "blk": 9,
}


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


# A poll and a request to it, for the tests that store or stream one.
POLL = uuid.UUID("00000000-0000-5000-8000-000000000001")
ARGS = RequestArgs(call="getvehicles", params={"rt": "22", "format": "json", "tmres": "s"})


def polled(*vehicles, poll_id=POLL, request_number=1):
    """A request that got a body holding `vehicles`, with its record's rows parsed as the client parses them."""
    raw = body(*vehicles)
    return PolledRequest(
        poll_id=poll_id,
        request_number=request_number,
        record=RequestRecord(
            request=ARGS,
            raw=raw,
            http_status=200,
            error=None,
            request_start_time=POLLED_AT - timedelta(seconds=1),
            request_end_time=POLLED_AT,
            parsed=parse_vehicles(raw, polled_at=POLLED_AT).records,
        ),
    )


@pytest.fixture(scope="session")
def postgres():
    """One Postgres container for the whole run, started by testcontainers."""
    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg") as container:
        yield container


@pytest.fixture
def database(postgres):
    """A database migrated to the latest revision, as a psycopg connection string. Emptied after the test."""
    config = Config(toml_file=str(REPO / "pyproject.toml"))
    config.set_main_option("sqlalchemy.url", postgres.get_connection_url())
    command.upgrade(config, "head")
    yield postgres.get_connection_url(driver=None)
    command.downgrade(config, "base")


@pytest.fixture(scope="session")
def redis_server():
    """One Redis container for the whole run, started by testcontainers."""
    with RedisContainer(REDIS_IMAGE) as container:
        yield container


@pytest.fixture
def redis(redis_server):
    """A client on an empty Redis. Emptied again after the test."""
    client = redis_server.get_client()
    client.flushall()
    yield client
    client.flushall()
    client.close()
