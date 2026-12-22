import pytest

import sentry_sdk


@pytest.fixture
def capture_spotlight_envelopes(monkeypatch):
    def inner():
        envelopes = []
        test_spotlight = sentry_sdk.get_client().spotlight
        old_capture_envelope = test_spotlight.capture_envelope

        def append_envelope(envelope):
            envelopes.append(envelope)
            return old_capture_envelope(envelope)

        monkeypatch.setattr(test_spotlight, "capture_envelope", append_envelope)
        return envelopes

    return inner


def test_spotlight_off_by_default(sentry_init):
    sentry_init()
    assert sentry_sdk.get_client().spotlight is None


def test_spotlight_default_url(sentry_init):
    sentry_init(spotlight=True)

    spotlight = sentry_sdk.get_client().spotlight
    assert spotlight is not None
    assert spotlight.url == "http://localhost:8969/stream"


def test_spotlight_custom_url(sentry_init):
    sentry_init(spotlight="http://foobar@test.com/132")

    spotlight = sentry_sdk.get_client().spotlight
    assert spotlight is not None
    assert spotlight.url == "http://foobar@test.com/132"


def test_spotlight_envelope(sentry_init, capture_spotlight_envelopes):
    sentry_init(spotlight=True)
    envelopes = capture_spotlight_envelopes()

    try:
        raise ValueError("aha!")
    except Exception:
        sentry_sdk.capture_exception()

    (envelope,) = envelopes
    payload = envelope.items[0].payload.json

    assert payload["exception"]["values"][0]["value"] == "aha!"


def test_spotlight_receives_unsampled_errors(
    sentry_init,
    capture_envelopes,
    capture_record_lost_event_calls,
    capture_spotlight_envelopes,
):
    sentry_init(spotlight=True, dsn="https://key@example.com/1", sample_rate=0.0)
    envelopes = capture_envelopes()
    lost_events = capture_record_lost_event_calls()
    spotlight_envelopes = capture_spotlight_envelopes()

    event_id = sentry_sdk.capture_message("unsampled")

    (envelope,) = spotlight_envelopes
    assert envelope.get_event()["message"] == "unsampled"

    # Nothing changes for Sentry
    assert event_id is None
    assert envelopes == []
    assert lost_events == [("sample_rate", "error", None, 1)]


@pytest.mark.parametrize(
    "options, sampled_flag, expected_lost_events",
    [
        ({"traces_sample_rate": 0.0}, ["0"], [("sample_rate", "span", None, 1)] * 2),
        (
            {"traces_sampler": lambda _: 0},
            ["0"],
            [("sample_rate", "span", None, 1)] * 2,
        ),
        ({}, [], []),
    ],
)
def test_spotlight_receives_unsampled_spans(
    sentry_init,
    capture_items,
    capture_record_lost_event_calls,
    capture_spotlight_envelopes,
    options,
    sampled_flag,
    expected_lost_events,
):
    sentry_init(spotlight=True, dsn="https://key@example.com/1", **options)
    items = capture_items()
    lost_events = capture_record_lost_event_calls()
    spotlight_envelopes = capture_spotlight_envelopes()

    with sentry_sdk.traces.start_span(name="segment") as segment:
        with sentry_sdk.traces.start_span(name="child") as child:
            sentry_sdk.logger.info("log in an unsampled span")
            traceparent = sentry_sdk.get_traceparent()

    sentry_sdk.flush()

    spans = {
        span["name"]: span
        for envelope in spotlight_envelopes
        for item in envelope.items
        if item.type == "span"
        for span in item.payload.json["items"]
    }
    assert set(spans) == {"segment", "child"}
    assert spans["child"]["parent_span_id"] == spans["segment"]["span_id"]
    assert spans["child"]["trace_id"] == segment.trace_id == child.trace_id

    # Sentry gets no span, and no ID of a span it never sees on the log
    (log,) = items
    assert log.type == "log"
    assert "span_id" not in log.payload
    assert lost_events == expected_lost_events
    assert traceparent.split("-")[2:] == sampled_flag


def test_spotlight_receives_sampled_telemetry_once(
    sentry_init, capture_spotlight_envelopes
):
    sentry_init(spotlight=True, dsn="https://key@example.com/1", traces_sample_rate=1.0)
    spotlight_envelopes = capture_spotlight_envelopes()

    with sentry_sdk.traces.start_span(name="sampled"):
        sentry_sdk.capture_message("sampled")

    sentry_sdk.flush()

    item_types = [item.type for envelope in spotlight_envelopes for item in envelope]
    assert sorted(item_types) == ["event", "span"]


def test_spotlight_true_with_env_url_uses_env_url(sentry_init, monkeypatch):
    """Per spec: spotlight=True + env URL -> use env URL"""
    monkeypatch.setenv("SENTRY_SPOTLIGHT", "http://custom:9999/stream")
    sentry_init(spotlight=True)

    spotlight = sentry_sdk.get_client().spotlight
    assert spotlight is not None
    assert spotlight.url == "http://custom:9999/stream"


def test_spotlight_false_ignores_env_var(sentry_init, monkeypatch, caplog):
    """Per spec: spotlight=False ignores env var and logs warning"""
    import logging

    with caplog.at_level(logging.WARNING, logger="sentry_sdk.errors"):
        monkeypatch.setenv("SENTRY_SPOTLIGHT", "true")
        sentry_init(spotlight=False, debug=True)

        assert sentry_sdk.get_client().spotlight is None
        assert "ignoring SENTRY_SPOTLIGHT environment variable" in caplog.text


def test_spotlight_config_url_overrides_env_url_with_warning(
    sentry_init, monkeypatch, caplog
):
    """Per spec: config URL takes precedence over env URL with warning"""
    import logging

    with caplog.at_level(logging.WARNING, logger="sentry_sdk.errors"):
        monkeypatch.setenv("SENTRY_SPOTLIGHT", "http://env:9999/stream")
        sentry_init(spotlight="http://config:8888/stream", debug=True)

        spotlight = sentry_sdk.get_client().spotlight
        assert spotlight is not None
        assert spotlight.url == "http://config:8888/stream"
        assert "takes precedence over" in caplog.text


def test_spotlight_config_url_same_as_env_no_warning(sentry_init, monkeypatch, caplog):
    """No warning when config URL matches env URL"""
    import logging

    with caplog.at_level(logging.WARNING, logger="sentry_sdk.errors"):
        monkeypatch.setenv("SENTRY_SPOTLIGHT", "http://same:9999/stream")
        sentry_init(spotlight="http://same:9999/stream", debug=True)

        spotlight = sentry_sdk.get_client().spotlight
        assert spotlight is not None
        assert spotlight.url == "http://same:9999/stream"
        assert "takes precedence over" not in caplog.text


def test_spotlight_receives_session_envelopes(sentry_init, capture_spotlight_envelopes):
    """Spotlight should receive session envelopes, not just error events"""
    sentry_init(spotlight=True, release="test-release")
    envelopes = capture_spotlight_envelopes()

    # Start and end a session
    sentry_sdk.get_isolation_scope().start_session()
    sentry_sdk.get_isolation_scope().end_session()
    sentry_sdk.flush()

    # Should have received at least one envelope with session data
    assert len(envelopes) > 0
