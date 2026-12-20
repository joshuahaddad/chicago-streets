"""The key stays out of every path that reports an exception from a Bus Tracker call (#30).

The client raises `from None`, which sets `__suppress_context__` but keeps `__context__`: the httpx
exception, its message holding the URL and the key, is still reachable from what leaves a call. A
reporter is safe only if it respects `__suppress_context__`. Each test here raises a `CallError` from
an httpx failure whose message holds the key, and runs it through one reporter.

A timeout is guarded twice: `BusTrackerUnavailable` hides tenacity's `RetryError`, and the `Transient`
that error is raised from hides httpx's. Either alone keeps the key out of these reporters.
"""

import io
import logging
from datetime import datetime

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from chicago_streets.ingest.bus_tracker import poller
from chicago_streets.ingest.bus_tracker.client import CTABusAPI
from chicago_streets.ingest.bus_tracker.errors import BusTrackerUnavailable, CallError, UnhandledError
from chicago_streets.ingest.bus_tracker.retry import RetrySettings

KEY = "fake-key-30"  # Not a real key.
URL = "https://www.ctabustracker.com/bustime/api/v3/getvehicles?key=" + KEY


def raised_by(failure: Exception) -> CallError:
    """The CallError a vehicles call raises when every request fails with `failure`."""

    def transport(request: httpx.Request) -> httpx.Response:
        raise failure

    api = CTABusAPI(
        http=httpx.Client(transport=httpx.MockTransport(transport)),
        key=KEY,
        settings=RetrySettings(),
        now=lambda: datetime(2026, 11, 20, 14, 16, 0),
        monotonic=lambda: 0.0,
        sleep=lambda seconds: None,
    )
    with pytest.raises(CallError) as raised:
        api.get_vehicles(("22",))
    return raised.value


# A timeout is retried until the attempts run out: BusTrackerUnavailable. httpx.InvalidURL isn't an
# httpx.HTTPError, so the client doesn't retry it: UnhandledError.
FAILURES = [
    pytest.param(httpx.ReadTimeout("timed out: " + URL), BusTrackerUnavailable, id="timeout"),
    pytest.param(httpx.InvalidURL("bad URL: " + URL), UnhandledError, id="foreign"),
]


def context_chain(error: BaseException) -> str:
    """Every message reachable by `__cause__` and `__context__`, ignoring `__suppress_context__`."""
    messages, seen = [], set()
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        messages.append(str(current))
        pending += [current.__cause__, current.__context__]
    return "\n".join(messages)


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
def test_the_key_is_still_reachable_by_a_reporter_that_ignores_suppress_context(failure, expected):
    # Why the reporters below matter: from None hides the original, it doesn't remove it.
    error = raised_by(failure)

    assert isinstance(error, expected)
    assert error.__suppress_context__
    assert KEY in context_chain(error)


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
def test_logger_exception_leaves_out_the_key(failure, expected):
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    logger = logging.getLogger("test_exception_reporters")
    logger.addHandler(handler)
    try:
        try:
            raise raised_by(failure)
        except CallError:
            logger.exception("poll failed")
    finally:
        logger.removeHandler(handler)

    assert expected.__name__ in output.getvalue()
    assert KEY not in output.getvalue()


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
def test_the_pollers_unhandled_log_leaves_out_the_key(failure, expected, caplog):
    with caplog.at_level(logging.ERROR, logger=poller.logger.name):
        poller.log_unhandled(raised_by(failure))

    assert expected.__name__ in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize(("failure", "expected"), FAILURES)
def test_opentelemetry_record_exception_leaves_out_the_key(failure, expected):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)

    # record_exception both by hand and as the span does itself when an exception leaves it.
    with pytest.raises(CallError), tracer.start_as_current_span("poll") as span:
        error = raised_by(failure)
        span.record_exception(error)
        raise error

    (finished,) = exporter.get_finished_spans()
    exported = finished.to_json()
    assert len(finished.events) == 2
    assert expected.__name__ in exported
    assert KEY not in exported
