from collections import Counter
from unittest import mock

import pytest
from sentry_conventions.attributes import ATTRIBUTE
from werkzeug.test import Client, EnvironBuilder

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.integrations.wsgi import (
    SentryWsgiMiddleware,
    _response_is_streamed,
    _ScopedResponse,
    get_request_url,
)
from tests.integrations.utils import DATA_COLLECTION_USER_INFO_CASES


@pytest.fixture
def crashing_app():
    def app(environ, start_response):
        1 / 0

    return app


class IterableApp:
    def __init__(self, iterable):
        self.iterable = iterable

    def __call__(self, environ, start_response):
        return self.iterable


class ExitingIterable:
    def __init__(self, exc_func):
        self._exc_func = exc_func

    def __iter__(self):
        return self

    def __next__(self):
        raise self._exc_func()

    def next(self):
        return type(self).__next__(self)


def test_basic(sentry_init, crashing_app, capture_events):
    sentry_init()
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ZeroDivisionError):
        client.get("/")

    (event,) = events

    assert event["transaction"] == "generic WSGI request"
    assert event["request"] == {
        "env": {"SERVER_NAME": "localhost", "SERVER_PORT": "80"},
        "headers": {"Host": "localhost"},
        "method": "GET",
        "url": "http://localhost/",
    }


@pytest.mark.parametrize("path_info", ("bark/", "/bark/"))
@pytest.mark.parametrize("script_name", ("woof/woof", "woof/woof/"))
def test_script_name_is_respected(
    sentry_init, crashing_app, capture_events, script_name, path_info
):
    sentry_init()
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ZeroDivisionError):
        # setting url with PATH_INFO: bark/, HTTP_HOST: dogs.are.great and SCRIPT_NAME: woof/woof/
        client.get(path_info, f"https://dogs.are.great/{script_name}")

    (event,) = events

    assert event["request"]["url"] == "https://dogs.are.great/woof/woof/bark/"


@pytest.mark.parametrize("zero_code", [0, None])
def test_systemexit_zero_is_ignored(sentry_init, capture_events, zero_code):
    sentry_init()
    iterable = ExitingIterable(lambda: SystemExit(zero_code))
    app = SentryWsgiMiddleware(IterableApp(iterable))
    client = Client(app)
    events = capture_events()

    with pytest.raises(SystemExit):
        client.get("/")

    assert len(events) == 0


@pytest.mark.parametrize("nonzero_code", ["", "foo", 1, 2])
def test_systemexit_nonzero_is_captured(sentry_init, capture_events, nonzero_code):
    sentry_init()
    iterable = ExitingIterable(lambda: SystemExit(nonzero_code))
    app = SentryWsgiMiddleware(IterableApp(iterable))
    client = Client(app)
    events = capture_events()

    with pytest.raises(SystemExit):
        client.get("/")

    (event,) = events

    assert "exception" in event
    exc = event["exception"]["values"][-1]
    assert exc["type"] == "SystemExit"
    assert exc["value"] == str(nonzero_code)
    assert event["level"] == "error"


def test_keyboard_interrupt_is_captured(sentry_init, capture_events):
    sentry_init()
    iterable = ExitingIterable(lambda: KeyboardInterrupt())
    app = SentryWsgiMiddleware(IterableApp(iterable))
    client = Client(app)
    events = capture_events()

    with pytest.raises(KeyboardInterrupt):
        client.get("/")

    (event,) = events

    assert "exception" in event
    exc = event["exception"]["values"][-1]
    assert exc["type"] == "KeyboardInterrupt"
    assert exc["value"] == ""
    assert event["level"] == "error"


def test_transaction_with_error(
    sentry_init,
    capture_items,
):
    def dogpark(environ, start_response):
        raise ValueError("Fetch aborted. The ball was not returned.")

    sentry_init(
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("event", "span")

    with pytest.raises(ValueError, match="Fetch aborted"):
        client.get("http://dogs.are.great/sit/stay/rollover/")

    sentry_sdk.flush()

    assert len(items) == 2
    assert items[0].type == "event"
    assert items[1].type == "span"

    error_event = items[0].payload
    span_item = items[1].payload

    assert error_event["contexts"]["trace"]["op"] == "http.server"
    assert error_event["exception"]["values"][0]["type"] == "ValueError"
    assert error_event["exception"]["values"][0]["mechanism"]["type"] == "wsgi"
    assert error_event["exception"]["values"][0]["mechanism"]["handled"] is False
    assert (
        error_event["exception"]["values"][0]["value"]
        == "Fetch aborted. The ball was not returned."
    )

    assert span_item["trace_id"] == error_event["contexts"]["trace"]["trace_id"]
    assert span_item["span_id"] == error_event["contexts"]["trace"]["span_id"]
    assert span_item["status"] == "error"


@pytest.mark.parametrize(
    "data_collection, expect_query",
    [
        pytest.param({}, True, id="data_collection_default"),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            False,
            id="data_collection_query_off",
        ),
    ],
)
def test_transaction_no_error(
    sentry_init,
    capture_items,
    data_collection,
    expect_query,
):
    def dogpark(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    sentry_init(
        data_collection=data_collection,
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get("/dogs/are/great?toy=tennisball")

    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["is_segment"] is True
    assert span["name"] == "generic WSGI request"
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == "http.server"
    assert span["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE] == "route"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert span["status"] == "ok"

    assert span["attributes"][ATTRIBUTE.URL_PATH] == "/dogs/are/great"
    if expect_query:
        assert (
            span["attributes"][ATTRIBUTE.URL_FULL]
            == "http://localhost/dogs/are/great?toy=tennisball"
        )
        assert span["attributes"][ATTRIBUTE.HTTP_QUERY] == "toy=tennisball"
    else:
        assert (
            span["attributes"][ATTRIBUTE.URL_FULL] == "http://localhost/dogs/are/great"
        )
        assert ATTRIBUTE.HTTP_QUERY not in span["attributes"]


def test_has_trace_if_performance_enabled(
    sentry_init,
    capture_items,
):
    def dogpark(environ, start_response):
        capture_message("Attempting to fetch the ball")
        raise ValueError("Fetch aborted. The ball was not returned.")

    sentry_init(
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("event", "span")

    with pytest.raises(ValueError, match="Fetch aborted"):
        client.get("http://dogs.are.great/sit/stay/rollover/")

    sentry_sdk.flush()

    msg_event, error_event, span_item = items

    assert msg_event.type == "event"
    msg_event = msg_event.payload
    assert msg_event["contexts"]["trace"]
    assert "trace_id" in msg_event["contexts"]["trace"]

    assert error_event.type == "event"
    error_event = error_event.payload
    assert error_event["contexts"]["trace"]
    assert "trace_id" in error_event["contexts"]["trace"]

    assert span_item.type == "span"
    span_item = span_item.payload
    assert span_item["trace_id"] is not None

    assert (
        msg_event["contexts"]["trace"]["trace_id"]
        == error_event["contexts"]["trace"]["trace_id"]
        == span_item["trace_id"]
    )


def test_has_trace_if_performance_disabled(
    sentry_init,
    capture_events,
):
    def dogpark(environ, start_response):
        capture_message("Attempting to fetch the ball")
        raise ValueError("Fetch aborted. The ball was not returned.")

    sentry_init()
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ValueError, match="Fetch aborted"):
        client.get("http://dogs.are.great/sit/stay/rollover/")

    msg_event, error_event = events

    assert msg_event["contexts"]["trace"]
    assert "trace_id" in msg_event["contexts"]["trace"]

    assert error_event["contexts"]["trace"]
    assert "trace_id" in error_event["contexts"]["trace"]


def test_trace_from_headers_if_performance_enabled(
    sentry_init,
    capture_items,
):
    def dogpark(environ, start_response):
        capture_message("Attempting to fetch the ball")
        raise ValueError("Fetch aborted. The ball was not returned.")

    sentry_init(
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("event", "span")

    trace_id = "582b43a4192642f0b136d5159a501701"
    sentry_trace_header = "{}-{}-{}".format(trace_id, "6e8f22c393e68f19", 1)

    with pytest.raises(ValueError, match="Fetch aborted"):
        client.get(
            "http://dogs.are.great/sit/stay/rollover/",
            headers={"sentry-trace": sentry_trace_header},
        )

    sentry_sdk.flush()

    msg_event, error_event, span_item = items

    assert msg_event.payload["contexts"]["trace"]["trace_id"] == trace_id
    assert error_event.payload["contexts"]["trace"]["trace_id"] == trace_id
    assert span_item.payload["trace_id"] == trace_id


def test_trace_from_headers_if_performance_disabled(
    sentry_init,
    capture_events,
):
    def dogpark(environ, start_response):
        capture_message("Attempting to fetch the ball")
        raise ValueError("Fetch aborted. The ball was not returned.")

    sentry_init()
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)
    events = capture_events()

    trace_id = "582b43a4192642f0b136d5159a501701"
    sentry_trace_header = "{}-{}-{}".format(trace_id, "6e8f22c393e68f19", 1)

    with pytest.raises(ValueError, match="Fetch aborted"):
        client.get(
            "http://dogs.are.great/sit/stay/rollover/",
            headers={"sentry-trace": sentry_trace_header},
        )

    msg_event, error_event = events

    assert msg_event["contexts"]["trace"]
    assert "trace_id" in msg_event["contexts"]["trace"]
    assert msg_event["contexts"]["trace"]["trace_id"] == trace_id

    assert error_event["contexts"]["trace"]
    assert "trace_id" in error_event["contexts"]["trace"]
    assert error_event["contexts"]["trace"]["trace_id"] == trace_id


def test_traces_sampler_gets_correct_values_in_sampling_context(
    sentry_init,
    DictionaryContaining,
):
    def app(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    traces_sampler = mock.Mock(return_value=True)
    sentry_init(
        traces_sampler=traces_sampler,
    )
    app = SentryWsgiMiddleware(app)
    client = Client(app)

    client.get("/dogs/are/great/")

    traces_sampler.assert_any_call(
        DictionaryContaining(
            {
                "transaction_context": DictionaryContaining(
                    {
                        "name": "generic WSGI request",
                    },
                ),
                "wsgi_environ": DictionaryContaining(
                    {
                        "PATH_INFO": "/dogs/are/great/",
                        "REQUEST_METHOD": "GET",
                    },
                ),
            }
        )
    )


def test_session_mode_defaults_to_request_mode_in_wsgi_handler(
    capture_envelopes,
    sentry_init,
):
    """
    Test that ensures that even though the default `session_mode` for
    auto_session_tracking is `application`, that flips to `request` when we are
    in the WSGI handler
    """

    def app(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    traces_sampler = mock.Mock(return_value=True)
    sentry_init(
        traces_sampler=traces_sampler,
    )
    app = SentryWsgiMiddleware(app)
    envelopes = capture_envelopes()

    client = Client(app)

    client.get("/dogs/are/great/")

    sentry_sdk.flush()

    session_envelopes = [
        e for e in envelopes if any(item.type == "sessions" for item in e.items)
    ]
    assert len(session_envelopes) == 1
    sess = session_envelopes[0]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json

    aggregates = sess_event["aggregates"]
    assert len(aggregates) == 1
    assert aggregates[0]["exited"] == 1


def test_auto_session_tracking_with_aggregates(
    sentry_init,
    capture_envelopes,
):
    """
    Test for correct session aggregates in auto session tracking.
    """

    def sample_app(environ, start_response):
        if environ["REQUEST_URI"] != "/dogs/are/great/":
            1 / 0

        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    traces_sampler = mock.Mock(return_value=True)
    sentry_init(
        traces_sampler=traces_sampler,
    )
    app = SentryWsgiMiddleware(sample_app)
    envelopes = capture_envelopes()
    assert len(envelopes) == 0

    client = Client(app)
    client.get("/dogs/are/great/")
    client.get("/dogs/are/great/")
    try:
        client.get("/trigger/an/error/")
    except ZeroDivisionError:
        pass

    sentry_sdk.flush()

    count_item_types = Counter()
    for envelope in envelopes:
        for item in envelope.items:
            count_item_types[item.type] += 1

    assert count_item_types["span"] == 3
    assert count_item_types["event"] == 1
    assert count_item_types["sessions"] == 1

    session_envelopes = [
        e for e in envelopes if any(item.type == "sessions" for item in e.items)
    ]
    assert len(session_envelopes) == 1
    session_aggregates = session_envelopes[0].items[0].payload.json["aggregates"]
    # Sum across buckets: sessions split by minute-truncated start time.
    assert sum(agg.get("exited", 0) for agg in session_aggregates) == 2
    assert sum(agg.get("crashed", 0) for agg in session_aggregates) == 1


def test_span_origin_manual(sentry_init, capture_items):
    def dogpark(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    sentry_init(
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(dogpark)

    items = capture_items("span")

    client = Client(app)
    client.get("/dogs/are/great/")

    sentry_sdk.flush()

    assert len(items) == 1
    assert items[0].payload["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"


def test_span_origin_custom(sentry_init, capture_items):
    def dogpark(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    sentry_init(
        traces_sample_rate=1.0,
    )
    app = SentryWsgiMiddleware(
        dogpark,
        span_origin="auto.dogpark.deluxe",
    )

    items = capture_items("span")

    client = Client(app)
    client.get("/dogs/are/great/")

    sentry_sdk.flush()

    assert len(items) == 1
    assert (
        items[0].payload["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.dogpark.deluxe"
    )


@pytest.mark.parametrize(
    "has_file_wrapper, has_fileno, expect_wrapped",
    [
        (True, True, False),  # both conditions met → unwrapped
        (False, True, True),  # no file_wrapper → wrapped
        (True, False, True),  # no fileno → wrapped
        (False, False, True),  # neither condition → wrapped
    ],
)
def test_file_response_wrapping(
    sentry_init, has_file_wrapper, has_fileno, expect_wrapped
):
    sentry_init()

    response_mock = mock.MagicMock()
    if not has_fileno:
        del response_mock.fileno

    def app(environ, start_response):
        start_response("200 OK", [])
        return response_mock

    environ_extra = {}
    if has_file_wrapper:
        environ_extra["wsgi.file_wrapper"] = mock.MagicMock()

    middleware = SentryWsgiMiddleware(app)

    result = middleware(
        {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/",
            "SERVER_NAME": "localhost",
            "SERVER_PORT": "80",
            "wsgi.url_scheme": "http",
            "wsgi.input": mock.MagicMock(),
            **environ_extra,
        },
        lambda status, headers: None,
    )

    if expect_wrapped:
        assert isinstance(result, _ScopedResponse)
    else:
        assert result is response_mock


def make_streaming_app(body):
    """A WSGI app whose framework integration reports that `body` is streamed."""

    def app(environ, start_response):
        start_response("200 OK", [])
        _response_is_streamed.set(True)
        return body

    return app


def test_segment_ends_when_app_returns_unless_body_is_streamed(
    sentry_init, capture_items
):
    def app(environ, start_response):
        start_response("200 OK", [])
        return iter([b"chunk"])

    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    SentryWsgiMiddleware(make_streaming_app(iter([b"chunk"])))(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    sentry_sdk.flush()
    assert items == []

    # The streamed request before this one must not affect it.
    SentryWsgiMiddleware(app)(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    sentry_sdk.flush()
    (span,) = items
    assert span.payload["is_segment"] is True


def test_segment_ends_when_streamed_body_is_read(sentry_init, capture_items):
    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    # A WSGI server reads the body after the app returns.
    app = make_streaming_app(iter([b"first chunk", b"last chunk"]))
    response = SentryWsgiMiddleware(app)(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    sentry_sdk.flush()
    assert items == []

    assert list(response) == [b"first chunk", b"last chunk"]
    sentry_sdk.flush()

    (span,) = items
    assert span.payload["is_segment"] is True
    assert span.payload["status"] == "ok"
    # Set on the request's isolation scope, which has been left by the time the body is read.
    assert span.payload["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] is True


def test_segment_ends_when_server_closes_unread_body(sentry_init, capture_items):
    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    app = make_streaming_app(iter([b"first chunk", b"last chunk"]))
    response = SentryWsgiMiddleware(app)(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    assert next(iter(response)) == b"first chunk"
    sentry_sdk.flush()
    assert items == []

    # A server stops reading and closes the body when the client goes away.
    response.close()
    sentry_sdk.flush()

    (span,) = items
    assert span.payload["is_segment"] is True


def test_segment_status_is_error_when_body_raises(
    sentry_init, capture_items, capture_events
):
    def body():
        yield b"first chunk"
        raise ValueError("The upstream went away.")

    sentry_init(traces_sample_rate=1.0)
    events = capture_events()
    items = capture_items("span")

    response = SentryWsgiMiddleware(make_streaming_app(body()))(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    with pytest.raises(ValueError, match="The upstream went away."):
        list(response)
    response.close()
    sentry_sdk.flush()

    (event,) = events
    assert event["exception"]["values"][0]["mechanism"]["type"] == "wsgi"
    (span,) = items
    assert span.payload["is_segment"] is True
    assert span.payload["status"] == "error"


def test_segment_status_is_error_when_closing_body_raises(
    sentry_init, capture_items, capture_events
):
    def body():
        try:
            yield b"first chunk"
            yield b"last chunk"
        finally:
            raise ValueError("Releasing the upstream connection failed.")

    sentry_init(traces_sample_rate=1.0)
    events = capture_events()
    items = capture_items("span")

    response = SentryWsgiMiddleware(make_streaming_app(body()))(
        EnvironBuilder().get_environ(), lambda status, headers: None
    )
    assert next(iter(response)) == b"first chunk"
    with pytest.raises(ValueError, match="Releasing the upstream connection failed."):
        response.close()
    sentry_sdk.flush()

    (event,) = events
    # The close() error chains the GeneratorExit it was raised during, so it comes last.
    exception = event["exception"]["values"][-1]
    assert exception["type"] == "ValueError"
    assert exception["mechanism"]["type"] == "wsgi"
    (span,) = items
    assert span.payload["is_segment"] is True
    assert span.payload["status"] == "error"


def test_segment_ends_when_file_response_is_not_wrapped(sentry_init, capture_items):
    file_response = mock.MagicMock()

    def file_app(environ, start_response):
        start_response("200 OK", [])
        return file_response

    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    # uWSGI serves the file itself, so the response never reaches _ScopedResponse.close().
    environ = EnvironBuilder().get_environ()
    environ["wsgi.file_wrapper"] = mock.MagicMock()
    result = SentryWsgiMiddleware(file_app)(environ, lambda status, headers: None)
    sentry_sdk.flush()

    assert result is file_response
    (span,) = items
    assert span.payload["is_segment"] is True


@pytest.mark.parametrize(
    "environ,use_x_forwarded_for,expected_url",
    [
        # Without use_x_forwarded_for, wsgi.url_scheme is used
        (
            {
                "wsgi.url_scheme": "http",
                "SERVER_NAME": "example.com",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
                "HTTP_X_FORWARDED_PROTO": "https",
            },
            False,
            "http://example.com/test",
        ),
        # With use_x_forwarded_for, HTTP_X_FORWARDED_PROTO is respected
        (
            {
                "wsgi.url_scheme": "http",
                "SERVER_NAME": "example.com",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
                "HTTP_X_FORWARDED_PROTO": "https",
            },
            True,
            "https://example.com/test",
        ),
        # With use_x_forwarded_for but no forwarded proto, wsgi.url_scheme is used
        (
            {
                "wsgi.url_scheme": "http",
                "SERVER_NAME": "example.com",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
            },
            True,
            "http://example.com/test",
        ),
        # Forwarded host with default https port is stripped using forwarded proto
        (
            {
                "wsgi.url_scheme": "http",
                "SERVER_NAME": "internal",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
                "HTTP_X_FORWARDED_PROTO": "https",
                "HTTP_X_FORWARDED_HOST": "example.com:443",
            },
            True,
            "https://example.com/test",
        ),
        # Forwarded host with non-default port is preserved
        (
            {
                "wsgi.url_scheme": "http",
                "SERVER_NAME": "internal",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
                "HTTP_X_FORWARDED_PROTO": "https",
                "HTTP_X_FORWARDED_HOST": "example.com:8443",
            },
            True,
            "https://example.com:8443/test",
        ),
        # Forwarded proto with HTTP_HOST (no forwarded host) strips default port
        (
            {
                "wsgi.url_scheme": "http",
                "HTTP_HOST": "example.com:443",
                "SERVER_NAME": "internal",
                "SERVER_PORT": "80",
                "PATH_INFO": "/test",
                "HTTP_X_FORWARDED_PROTO": "https",
            },
            True,
            "https://example.com/test",
        ),
    ],
    ids=[
        "ignores_forwarded_proto_when_disabled",
        "respects_forwarded_proto_when_enabled",
        "falls_back_to_url_scheme_when_no_forwarded_proto",
        "strips_default_https_port_from_forwarded_host",
        "preserves_non_default_port_on_forwarded_host",
        "strips_default_port_from_http_host_with_forwarded_proto",
    ],
)
def test_get_request_url_x_forwarded_proto(environ, use_x_forwarded_for, expected_url):
    assert get_request_url(environ, use_x_forwarded_for) == expected_url


@pytest.mark.parametrize(
    "data_collection, request_headers, expected_headers",
    [
        pytest.param(
            {},
            {"Authorization": "Bearer secret-token", "X-Custom-Header": "passthrough"},
            {
                "Authorization": "[Filtered]",
                "X-Custom-Header": "passthrough",
                "Host": "localhost",
            },
            id="default_redacts_sensitive",
        ),
        pytest.param(
            {"http_headers": {"request": {"mode": "off"}}},
            {"X-Forwarded-For": "1.2.3.4", "X-Custom-Header": "passthrough"},
            {},
            id="off_collects_no_headers",
        ),
        # Only headers matching an allowlist term (partial, case-insensitive)
        # keep their value; every other key is kept but redacted.
        pytest.param(
            {"http_headers": {"request": {"mode": "allowlist", "terms": ["custom"]}}},
            {"X-Forwarded-For": "1.2.3.4", "X-Custom-Header": "passthrough"},
            {
                "X-Custom-Header": "passthrough",
                "X-Forwarded-For": "[Filtered]",
                "Host": "[Filtered]",
            },
            id="allowlist_redacts_all_but_allowed_terms",
        ),
        pytest.param(
            {"http_headers": {"request": {"mode": "denylist", "terms": ["custom"]}}},
            {"X-Forwarded-For": "1.2.3.4", "X-Custom-Header": "passthrough"},
            {
                "X-Custom-Header": "[Filtered]",
                "X-Forwarded-For": "1.2.3.4",
                "Host": "localhost",
            },
            id="denylist_redacts_only_matched_terms",
        ),
    ],
)
def test_request_headers_data_collection(
    sentry_init,
    crashing_app,
    capture_events,
    capture_items,
    data_collection,
    request_headers,
    expected_headers,
):
    sentry_init(data_collection=data_collection, traces_sample_rate=1.0)
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()
    items = capture_items("span")

    with pytest.raises(ZeroDivisionError):
        client.get("/", headers=request_headers)

    (event,) = events

    assert event["request"]["headers"] == expected_headers

    sentry_sdk.flush()
    (span,) = [item.payload for item in items]
    span_headers = {
        key: value
        for key, value in span["attributes"].items()
        if key.startswith("http.request.header.")
    }
    assert span_headers == {
        f"http.request.header.{key.lower()}": [value]
        for key, value in expected_headers.items()
    }


def test_request_headers_data_collection_cookie_always_redacted(
    sentry_init, crashing_app, capture_events, capture_items
):
    """
    The ``cookie``/``set-cookie`` headers are always redacted in the
    data-collection path, even when explicitly allowlisted. A sibling header
    (``custom``) that is also allowlisted passes through, isolating the
    cookie override.

    The middleware is driven with an explicit environ because werkzeug's test
    ``Client`` manages its own cookie jar and strips the ``Cookie`` header.
    """
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "http_headers": {
                "request": {"mode": "allowlist", "terms": ["cookie", "custom"]}
            }
        },
    )
    app = SentryWsgiMiddleware(crashing_app)
    events = capture_events()
    items = capture_items("span")

    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "80",
        "wsgi.url_scheme": "http",
        "HTTP_COOKIE": "sessionid=secret",
        "HTTP_X_CUSTOM_HEADER": "passthrough",
    }

    with pytest.raises(ZeroDivisionError):
        list(app(environ, lambda status, headers: None))

    (event,) = events
    headers = event["request"]["headers"]

    assert headers["Cookie"] == "[Filtered]"
    assert headers["X-Custom-Header"] == "passthrough"

    sentry_sdk.flush()
    (span,) = [item.payload for item in items]
    assert span["attributes"]["http.request.header.cookie"] == ["[Filtered]"]
    assert span["attributes"]["http.request.header.x-custom-header"] == ["passthrough"]


@pytest.mark.parametrize(
    "data_collection, expected_query_string",
    [
        # The default denylist redacts the sensitive ``auth`` parameter.
        pytest.param(
            {},
            "toy=tennisball&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "denylist", "terms": ["toy"]}},
            "toy=%5BFiltered%5D&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_custom_terms",
        ),
        # allowlist with only ``toy`` allowed: ``color`` is redacted even though
        # it is not sensitive, proving the redaction comes from the allowlist.
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D",
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
    ],
)
def test_query_string_data_collection(
    sentry_init, crashing_app, capture_events, data_collection, expected_query_string
):
    sentry_init(data_collection=data_collection)
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ZeroDivisionError):
        client.get("/?toy=tennisball&color=red&auth=secret")

    (event,) = events

    if expected_query_string is None:
        assert "query_string" not in event["request"]
    else:
        assert event["request"]["query_string"] == expected_query_string


@pytest.mark.parametrize(
    "data_collection, expected_query",
    [
        pytest.param(
            {},
            "toy=tennisball&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "denylist", "terms": ["toy"]}},
            "toy=%5BFiltered%5D&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_custom_terms",
        ),
        # allowlist with only ``toy`` allowed: ``color`` is redacted even though
        # it is not sensitive, proving the redaction comes from the allowlist.
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D",
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
    ],
)
def test_span_http_query_data_collection(
    sentry_init, capture_items, data_collection, expected_query
):
    def dogpark(environ, start_response):
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    sentry_init(
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get("/dogs/are/great?toy=tennisball&color=red&auth=secret")

    sentry_sdk.flush()

    (span,) = [item.payload for item in items]

    if expected_query is None:
        assert ATTRIBUTE.HTTP_QUERY not in span["attributes"]
        assert (
            span["attributes"][ATTRIBUTE.URL_FULL] == "http://localhost/dogs/are/great"
        )
    else:
        assert span["attributes"][ATTRIBUTE.HTTP_QUERY] == expected_query
        assert (
            span["attributes"][ATTRIBUTE.URL_FULL]
            == f"http://localhost/dogs/are/great?{expected_query}"
        )
    assert span["attributes"][ATTRIBUTE.URL_PATH] == "/dogs/are/great"


@pytest.mark.parametrize("data_collection, expect_ip", DATA_COLLECTION_USER_INFO_CASES)
def test_user_info_span_attributes_data_collection(
    sentry_init, capture_items, data_collection, expect_ip
):
    def dogpark(environ, start_response):
        with sentry_sdk.start_span(name="child-span"):
            pass
        start_response("200 OK", [])
        return ["Go get the ball! Good dog!"]

    sentry_init(
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )
    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get("/dogs/are/great/", environ_base={"REMOTE_ADDR": "127.0.0.1"})

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    if expect_ip:
        assert server_span["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"
        assert child_span["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"
        assert server_span["attributes"][ATTRIBUTE.CLIENT_ADDRESS] == "127.0.0.1"
    else:
        assert ATTRIBUTE.USER_IP_ADDRESS not in server_span["attributes"]
        assert ATTRIBUTE.USER_IP_ADDRESS not in child_span["attributes"]
        assert ATTRIBUTE.CLIENT_ADDRESS not in server_span["attributes"]


@pytest.mark.parametrize("data_collection, expect_ip", DATA_COLLECTION_USER_INFO_CASES)
def test_user_info_error_event_data_collection(
    sentry_init, crashing_app, capture_events, data_collection, expect_ip
):
    sentry_init(data_collection=data_collection)
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ZeroDivisionError):
        client.get("/", environ_base={"REMOTE_ADDR": "127.0.0.1"})

    (event,) = events

    if expect_ip:
        assert event["user"]["ip_address"] == "127.0.0.1"
        assert event["request"]["env"]["REMOTE_ADDR"] == "127.0.0.1"
    else:
        assert "ip_address" not in event.get("user", {})
        assert "REMOTE_ADDR" not in event["request"]["env"]


def test_error_event_no_user_ip_address_without_remote_addr(
    sentry_init, crashing_app, capture_events
):
    sentry_init(data_collection={"user_info": True})
    app = SentryWsgiMiddleware(crashing_app)
    client = Client(app)
    events = capture_events()

    with pytest.raises(ZeroDivisionError):
        client.get("/")

    (event,) = events

    assert "ip_address" not in event.get("user", {})


@pytest.mark.parametrize(
    "client_kwargs, is_localhost",
    [
        # Default werkzeug client: REMOTE_ADDR=127.0.0.1, Host=localhost
        ({"path": "/dogs/"}, True),
        # IPv6 loopback
        ({"path": "/dogs/", "environ_base": {"REMOTE_ADDR": "::1"}}, True),
        # Localhost Host header with non-local IP
        (
            {
                "path": "http://localhost:8000/dogs/",
                "environ_overrides": {"REMOTE_ADDR": "1.2.3.4"},
            },
            True,
        ),
        # Non-local IP and non-local host
        (
            {
                "path": "/dogs/",
                "base_url": "http://example.com",
                "environ_overrides": {"REMOTE_ADDR": "1.2.3.4"},
            },
            False,
        ),
    ],
)
def test_is_localhost_attribute(
    sentry_init, capture_items, client_kwargs, is_localhost
):
    def dogpark(environ, start_response):
        with sentry_sdk.start_span(name="child-span"):
            pass
        start_response("200 OK", [])
        return ["woof"]

    sentry_init(traces_sample_rate=1.0)

    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get(**client_kwargs)

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    assert server_span["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] is is_localhost
    assert child_span["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] is is_localhost


def test_user_agent_attribute(sentry_init, capture_items):
    def dogpark(environ, start_response):
        with sentry_sdk.start_span(name="child-span"):
            pass
        start_response("200 OK", [])
        return ["woof"]

    sentry_init(
        traces_sample_rate=1.0,
    )

    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get("/dogs/", headers={"User-Agent": "TestBrowser/1.0"})

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    assert server_span["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL] == "TestBrowser/1.0"
    assert child_span["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL] == "TestBrowser/1.0"


def test_ignore_spans_request_attributes(sentry_init, capture_items):
    def dogpark(environ, start_response):
        with sentry_sdk.start_span(name="child-span"):
            pass
        start_response("200 OK", [])
        return ["woof"]

    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=[{"attributes": {ATTRIBUTE.URL_PATH: "/health"}}],
    )

    app = SentryWsgiMiddleware(dogpark)
    client = Client(app)

    items = capture_items("span")

    client.get("/health")
    client.get("/dogs/")

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]
    assert child_span["name"] == "child-span"
    assert server_span["attributes"][ATTRIBUTE.URL_PATH] == "/dogs/"
