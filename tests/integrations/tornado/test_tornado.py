import json

import pytest
from sentry_conventions.attributes import ATTRIBUTE
from tornado.testing import AsyncHTTPTestCase
from tornado.web import Application, HTTPError, RequestHandler

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk._types import SENSITIVE_DATA_SUBSTITUTE
from sentry_sdk.integrations.tornado import TornadoIntegration
from tests.integrations.utils import (
    DATA_COLLECTION_REMOTE_ADDR_CASES,
    DATA_COLLECTION_USER_INFO_CASES,
)


@pytest.fixture
def tornado_testcase(request):
    # Take the unittest class provided by tornado and manually call its setUp
    # and tearDown.
    #
    # The pytest plugins for tornado seem too complicated to use, as they for
    # some reason assume I want to write my tests in async code.
    def inner(app):
        class TestBogus(AsyncHTTPTestCase):
            def get_app(self):
                return app

            def bogustest(self):
                # We need to pass a valid test method name to the ctor, so this
                # is the method. It does nothing.
                pass

        self = TestBogus("bogustest")
        self.setUp()
        request.addfinalizer(self.tearDown)
        return self

    return inner


class CrashingHandler(RequestHandler):
    def get(self):
        sentry_sdk.get_isolation_scope().set_tag("foo", "42")
        1 / 0

    def post(self):
        sentry_sdk.get_isolation_scope().set_tag("foo", "43")
        1 / 0


class CrashingWithMessageHandler(RequestHandler):
    def get(self):
        capture_message("hi")
        1 / 0


class HelloHandler(RequestHandler):
    async def get(self):
        sentry_sdk.get_isolation_scope().set_tag("foo", "42")

        return b"hello"

    async def post(self):
        sentry_sdk.get_isolation_scope().set_tag("foo", "43")

        return b"hello"


class ChildSpanHandler(RequestHandler):
    def get(self):
        with sentry_sdk.start_span(name="child-span"):
            pass
        self.write("ok")


# Sent by every data-collection cookie test below. Mixes benign cookies
# (``theme``, ``lang``) with ones whose names match the data-collection
# sensitive denylist (``jwt``, ``identity``).
COOKIE_HEADER = "jwt=tokenval; theme=dark; lang=en; identity=alice"


@pytest.mark.parametrize(
    "data_collection, expected_cookies",
    [
        pytest.param(
            {},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": "dark",
                "lang": "en",
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_default",
        ),
        pytest.param(
            {"cookies": {"mode": "denylist", "terms": []}},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": "dark",
                "lang": "en",
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_denylist_empty_terms",
        ),
        pytest.param(
            {"cookies": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
        pytest.param(
            {"cookies": {"mode": "denylist"}},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": "dark",
                "lang": "en",
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"cookies": {"mode": "denylist", "terms": ["theme"]}},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": SENSITIVE_DATA_SUBSTITUTE,
                "lang": "en",
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_denylist_custom_terms",
        ),
        pytest.param(
            {"cookies": {"mode": "allowlist", "terms": ["theme"]}},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": "dark",
                "lang": SENSITIVE_DATA_SUBSTITUTE,
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"cookies": {"mode": "allowlist", "terms": ["identity"]}},
            {
                "jwt": SENSITIVE_DATA_SUBSTITUTE,
                "theme": SENSITIVE_DATA_SUBSTITUTE,
                "lang": SENSITIVE_DATA_SUBSTITUTE,
                "identity": SENSITIVE_DATA_SUBSTITUTE,
            },
            id="data_collection_allowlist_sensitive_term",
        ),
    ],
)
def test_cookie_data_collection(
    tornado_testcase, sentry_init, capture_events, data_collection, expected_cookies
):
    sentry_init(integrations=[TornadoIntegration()], data_collection=data_collection)
    events = capture_events()
    client = tornado_testcase(Application([(r"/hi", CrashingHandler)]))

    response = client.fetch("/hi", headers={"Cookie": COOKIE_HEADER})
    assert response.code == 500

    (event,) = events
    if expected_cookies is None:
        assert "cookies" not in event["request"]
    else:
        assert event["request"]["cookies"] == expected_cookies


class QueryHandler(RequestHandler):
    async def get(self):
        self.write("ok")


_QUERY_PARAM_DATA_COLLECTION_CASES = [
    pytest.param(
        {"url_query_params": {"mode": "denylist", "terms": []}},
        "toy=tennisball&color=red&auth=%5BFiltered%5D",
        id="data_collection_denylist_empty_terms",
    ),
    pytest.param(
        {"url_query_params": {"mode": "off"}},
        None,
        id="data_collection_off",
    ),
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
    pytest.param(
        {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
        "toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D",
        id="data_collection_allowlist",
    ),
    pytest.param(
        {"url_query_params": {"mode": "allowlist", "terms": ["auth"]}},
        "toy=%5BFiltered%5D&color=%5BFiltered%5D&auth=%5BFiltered%5D",
        id="data_collection_allowlist_sensitive_term",
    ),
]


@pytest.mark.parametrize(
    "data_collection, expected_query", _QUERY_PARAM_DATA_COLLECTION_CASES
)
def test_url_query_data_collection(
    tornado_testcase, sentry_init, capture_items, data_collection, expected_query
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", QueryHandler)]))
    response = client.fetch("/hi?toy=tennisball&color=red&auth=secret")
    assert response.code == 200

    sentry_sdk.flush()

    (server_span,) = [item.payload for item in items]

    if expected_query is None:
        assert ATTRIBUTE.URL_QUERY not in server_span["attributes"]
        assert server_span["attributes"][ATTRIBUTE.URL_FULL].endswith("/hi")
        assert server_span["attributes"][ATTRIBUTE.URL_PATH] == "/hi"
    else:
        assert server_span["attributes"][ATTRIBUTE.URL_QUERY] == expected_query
        assert server_span["attributes"][ATTRIBUTE.URL_FULL].endswith(
            f"/hi?{expected_query}"
        )
        assert server_span["attributes"][ATTRIBUTE.URL_FULL].startswith("http://")
        assert server_span["attributes"][ATTRIBUTE.URL_PATH] == "/hi"


def test_url_query_data_collection_no_query_string(
    tornado_testcase, sentry_init, capture_items
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", QueryHandler)]))
    response = client.fetch("/hi")
    assert response.code == 200

    sentry_sdk.flush()

    (server_span,) = [item.payload for item in items]

    assert ATTRIBUTE.URL_QUERY not in server_span["attributes"]
    assert server_span["attributes"][ATTRIBUTE.URL_FULL].endswith("/hi")
    assert server_span["attributes"][ATTRIBUTE.URL_PATH] == "/hi"


def test_url_query_data_collection_repeated_and_blank_params(
    tornado_testcase, sentry_init, capture_items
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", QueryHandler)]))
    response = client.fetch("/hi?a=1&a=2&b=")
    assert response.code == 200

    sentry_sdk.flush()

    (server_span,) = [item.payload for item in items]

    assert server_span["attributes"][ATTRIBUTE.URL_QUERY] == "a=1&a=2&b="


@pytest.mark.parametrize(
    "data_collection, expect_body",
    [
        pytest.param({}, True, id="data_collection_http_bodies_default"),
        pytest.param(
            {"http_bodies": ["incoming_request"]},
            True,
            id="data_collection_http_bodies_incoming_request",
        ),
        pytest.param(
            {"http_bodies": ["outgoing_request"]},
            False,
            id="data_collection_http_bodies_outgoing_request_only",
        ),
        pytest.param(
            {"http_bodies": []}, False, id="data_collection_http_bodies_empty"
        ),
    ],
)
def test_request_body_data_collection(
    tornado_testcase, sentry_init, capture_items, data_collection, expect_body
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", HelloHandler)]))
    response = client.fetch("/hi", method="POST", body=b"heyoo")
    assert response.code == 200

    sentry_sdk.flush()

    (server_span,) = [item.payload for item in items]

    if expect_body:
        assert server_span["attributes"][ATTRIBUTE.HTTP_REQUEST_BODY_DATA] == "heyoo"
    else:
        assert ATTRIBUTE.HTTP_REQUEST_BODY_DATA not in server_span["attributes"]


def test_oversized_request_body_not_annotated_data_collection(
    tornado_testcase, sentry_init, capture_items
):
    """
    The gating happens before the size check, so an oversized body is dropped
    outright instead of being reported as removed because of the size limit.
    """
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        max_request_body_size="small",
        data_collection={"http_bodies": []},
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", HelloHandler)]))
    response = client.fetch("/hi", method="POST", body=b"a" * 2000)
    assert response.code == 200

    sentry_sdk.flush()

    (server_span,) = [item.payload for item in items]

    assert ATTRIBUTE.HTTP_REQUEST_BODY_DATA not in server_span["attributes"]


@pytest.mark.parametrize(
    "data_collection, expect_body",
    [
        pytest.param({}, True, id="data_collection_http_bodies_default"),
        pytest.param(
            {"http_bodies": ["incoming_request"]},
            True,
            id="data_collection_http_bodies_incoming_request",
        ),
        pytest.param(
            {"http_bodies": ["outgoing_request"]},
            False,
            id="data_collection_http_bodies_outgoing_request_only",
        ),
        pytest.param(
            {"http_bodies": []}, False, id="data_collection_http_bodies_empty"
        ),
    ],
)
def test_request_body_data_collection_event_processor(
    tornado_testcase, sentry_init, capture_events, data_collection, expect_body
):
    sentry_init(
        integrations=[TornadoIntegration()],
        data_collection=data_collection,
    )

    events = capture_events()

    data = {"hey": 42}
    client = tornado_testcase(Application([(r"/hi", CrashingHandler)]))
    response = client.fetch(
        "/hi",
        method="POST",
        body=json.dumps(data),
        headers={"Content-Type": "application/json"},
    )
    assert response.code == 500

    sentry_sdk.flush()

    (event,) = events

    if expect_body:
        assert event["request"]["data"] == data
    else:
        assert "data" not in event["request"]


@pytest.mark.parametrize(
    "data_collection, expect_query",
    [
        pytest.param({}, True, id="data_collection_default"),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            False,
            id="data_collection_url_query_params_off",
        ),
    ],
)
@pytest.mark.parametrize(
    "handler,code",
    [
        (CrashingHandler, 500),
        (HelloHandler, 200),
    ],
)
def test_transactions(
    tornado_testcase,
    sentry_init,
    capture_items,
    handler,
    code,
    data_collection,
    expect_query,
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("event", "span")

    client = tornado_testcase(Application([(r"/hi", handler)]))

    with sentry_sdk.start_span(name="client") as span:
        request_headers = dict(span._iter_headers())

    response = client.fetch(
        "/hi?foo=bar", method="POST", body=b"heyoo", headers=request_headers
    )
    assert response.code == code

    sentry_sdk.flush()

    spans = [i.payload for i in items if i.type == "span"]
    errors = [i.payload for i in items if i.type == "event"]

    client_segment, server_segment = spans

    if code == 500:
        assert len(errors) == 1
        server_error = errors[0]
        assert server_error["exception"]["values"][0]["type"] == "ZeroDivisionError"
        assert (
            server_error["transaction"]
            == "tests.integrations.tornado.test_tornado.CrashingHandler.post"
        )
        assert server_error["transaction_info"] == {"source": "component"}
        assert (
            server_error["contexts"]["trace"]["trace_id"] == server_segment["trace_id"]
        )

    expected_handler = (
        "tests.integrations.tornado.test_tornado.HelloHandler.post"
        if code == 200
        else "tests.integrations.tornado.test_tornado.CrashingHandler.post"
    )
    assert server_segment["name"] == expected_handler
    assert (
        server_segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE]
        == "component"
    )
    assert server_segment["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "POST"
    assert server_segment["attributes"][ATTRIBUTE.HTTP_REQUEST_BODY_DATA] == "heyoo"
    assert server_segment["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == code
    assert server_segment["status"] == ("ok" if code == 200 else "error")
    assert client_segment["trace_id"] == server_segment["trace_id"]

    assert server_segment["attributes"][ATTRIBUTE.URL_PATH] == "/hi"
    if expect_query:
        assert server_segment["attributes"][ATTRIBUTE.URL_QUERY] == "foo=bar"
        assert server_segment["attributes"][ATTRIBUTE.URL_FULL].endswith("/hi?foo=bar")
        assert server_segment["attributes"][ATTRIBUTE.URL_FULL].startswith("http://")
    else:
        assert ATTRIBUTE.URL_QUERY not in server_segment["attributes"]
        assert server_segment["attributes"][ATTRIBUTE.URL_FULL].endswith("/hi")


def test_400_not_logged(tornado_testcase, sentry_init, capture_events):
    sentry_init(integrations=[TornadoIntegration()])
    events = capture_events()

    class CrashingHandler(RequestHandler):
        def get(self):
            raise HTTPError(400, "Oops")

    client = tornado_testcase(Application([(r"/", CrashingHandler)]))

    response = client.fetch("/")
    assert response.code == 400

    assert not events


def test_user_auth(tornado_testcase, sentry_init, capture_events):
    sentry_init(
        integrations=[TornadoIntegration()],
        data_collection={"user_info": True},
    )
    events = capture_events()

    class UserHandler(RequestHandler):
        def get(self):
            1 / 0

        def get_current_user(self):
            return 42

    class NoUserHandler(RequestHandler):
        def get(self):
            1 / 0

    client = tornado_testcase(
        Application([(r"/auth", UserHandler), (r"/noauth", NoUserHandler)])
    )

    # has user
    response = client.fetch("/auth")
    assert response.code == 500

    (event,) = events
    (exception,) = event["exception"]["values"]
    assert exception["type"] == "ZeroDivisionError"

    assert event["user"] == {"is_authenticated": True}

    events.clear()

    # has no user
    response = client.fetch("/noauth")
    assert response.code == 500

    (event,) = events
    (exception,) = event["exception"]["values"]
    assert exception["type"] == "ZeroDivisionError"

    assert "user" not in event


@pytest.mark.parametrize(
    "data_collection, expect_user", DATA_COLLECTION_USER_INFO_CASES
)
def test_user_auth_data_collection(
    tornado_testcase, sentry_init, capture_events, data_collection, expect_user
):
    sentry_init(integrations=[TornadoIntegration()], data_collection=data_collection)
    events = capture_events()

    class UserHandler(RequestHandler):
        def get(self):
            1 / 0

        def get_current_user(self):
            return 42

    client = tornado_testcase(Application([(r"/auth", UserHandler)]))

    response = client.fetch("/auth")
    assert response.code == 500

    (event,) = events
    if expect_user:
        assert event["user"] == {"is_authenticated": True}
    else:
        assert "is_authenticated" not in event.get("user", {})


def test_formdata(tornado_testcase, sentry_init, capture_events):
    sentry_init(integrations=[TornadoIntegration()])
    events = capture_events()

    class FormdataHandler(RequestHandler):
        def post(self):
            raise ValueError(json.dumps(sorted(self.request.body_arguments)))

    client = tornado_testcase(Application([(r"/form", FormdataHandler)]))

    response = client.fetch(
        "/form?queryarg=1",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=b"field1=value1&field2=value2",
    )

    assert response.code == 500

    (event,) = events
    (exception,) = event["exception"]["values"]
    assert exception["value"] == '["field1", "field2"]'
    assert event["request"]["data"] == {"field1": ["value1"], "field2": ["value2"]}


def test_json(tornado_testcase, sentry_init, capture_events):
    sentry_init(integrations=[TornadoIntegration()])
    events = capture_events()

    class FormdataHandler(RequestHandler):
        def post(self):
            raise ValueError(json.dumps(sorted(self.request.body_arguments)))

    client = tornado_testcase(Application([(r"/form", FormdataHandler)]))

    response = client.fetch(
        "/form?queryarg=1",
        method="POST",
        headers={"Content-Type": "application/json"},
        body=b"""
        {"foo": {"bar": 42}}
        """,
    )

    assert response.code == 500

    (event,) = events
    (exception,) = event["exception"]["values"]
    assert exception["value"] == "[]"
    assert event
    assert event["request"]["data"] == {"foo": {"bar": 42}}


def test_error_has_new_trace_context_performance_enabled(
    tornado_testcase, sentry_init, capture_items
):
    """
    Check if a 'trace' context is added to events when performance monitoring is enabled.
    """
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items()

    client = tornado_testcase(Application([(r"/hi", CrashingWithMessageHandler)]))
    client.fetch("/hi")

    sentry_sdk.flush()

    (message, error, span) = [item.payload for item in items]

    assert "trace" in message["contexts"]
    assert "trace_id" in message["contexts"]["trace"]

    assert "trace" in error["contexts"]
    assert "trace_id" in error["contexts"]["trace"]

    assert (
        message["contexts"]["trace"]["trace_id"]
        == error["contexts"]["trace"]["trace_id"]
    )
    assert message["contexts"]["trace"]["trace_id"] == span["trace_id"]


def test_error_has_new_trace_context_performance_disabled(
    tornado_testcase, sentry_init, capture_events
):
    """
    Check if a 'trace' context is added to events when performance monitoring is disabled.
    """
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=None,  # this is the default, just added for clarity
    )
    events = capture_events()

    client = tornado_testcase(Application([(r"/hi", CrashingWithMessageHandler)]))
    client.fetch("/hi")

    (msg_event, error_event) = events

    assert "trace" in msg_event["contexts"]
    assert "trace_id" in msg_event["contexts"]["trace"]

    assert "trace" in error_event["contexts"]
    assert "trace_id" in error_event["contexts"]["trace"]

    assert (
        msg_event["contexts"]["trace"]["trace_id"]
        == error_event["contexts"]["trace"]["trace_id"]
    )


def test_error_has_existing_trace_context_performance_enabled(
    tornado_testcase, sentry_init, capture_items
):
    """
    Check if a 'trace' context is added to events
    from the incoming 'sentry-trace' header when performance monitoring is enabled.
    """
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items()

    trace_id = "471a43a4192642f0b136d5159a501701"
    parent_span_id = "6e8f22c393e68f19"
    parent_sampled = 1
    sentry_trace_header = "{}-{}-{}".format(trace_id, parent_span_id, parent_sampled)

    headers = {"sentry-trace": sentry_trace_header}

    client = tornado_testcase(Application([(r"/hi", CrashingWithMessageHandler)]))
    client.fetch("/hi", headers=headers)

    sentry_sdk.flush()

    (message, error, span) = [item.payload for item in items]

    assert "trace" in message["contexts"]
    assert "trace_id" in message["contexts"]["trace"]

    assert "trace" in error["contexts"]
    assert "trace_id" in error["contexts"]["trace"]

    assert (
        message["contexts"]["trace"]["trace_id"]
        == error["contexts"]["trace"]["trace_id"]
        == "471a43a4192642f0b136d5159a501701"
    )


def test_error_has_existing_trace_context_performance_disabled(
    tornado_testcase, sentry_init, capture_events
):
    """
    Check if a 'trace' context is added to events
    from the incoming 'sentry-trace' header when performance monitoring is disabled.
    """
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=None,  # this is the default, just added for clarity
    )
    events = capture_events()

    trace_id = "471a43a4192642f0b136d5159a501701"
    parent_span_id = "6e8f22c393e68f19"
    parent_sampled = 1
    sentry_trace_header = "{}-{}-{}".format(trace_id, parent_span_id, parent_sampled)

    headers = {"sentry-trace": sentry_trace_header}

    client = tornado_testcase(Application([(r"/hi", CrashingWithMessageHandler)]))
    client.fetch("/hi", headers=headers)

    (msg_event, error_event) = events

    assert "trace" in msg_event["contexts"]
    assert "trace_id" in msg_event["contexts"]["trace"]

    assert "trace" in error_event["contexts"]
    assert "trace_id" in error_event["contexts"]["trace"]

    assert (
        msg_event["contexts"]["trace"]["trace_id"]
        == error_event["contexts"]["trace"]["trace_id"]
        == "471a43a4192642f0b136d5159a501701"
    )


def test_span_origin(
    tornado_testcase,
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", CrashingHandler)]))

    client.fetch(
        "/hi?foo=bar", headers={"Cookie": "name=value; name2=value2; name3=value3"}
    )

    sentry_sdk.flush()

    (segment,) = [i.payload for i in items]
    assert segment["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.tornado"


@pytest.mark.parametrize("data_collection, expect_ip", DATA_COLLECTION_USER_INFO_CASES)
def test_user_ip_address_on_all_spans(
    tornado_testcase, sentry_init, capture_items, data_collection, expect_ip
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", ChildSpanHandler)]))
    client.fetch("/hi")

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    if expect_ip:
        assert server_span["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"
        assert child_span["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"
    else:
        assert ATTRIBUTE.USER_IP_ADDRESS not in server_span["attributes"]
        assert ATTRIBUTE.USER_IP_ADDRESS not in child_span["attributes"]


@pytest.mark.parametrize("data_collection, expect_ip", DATA_COLLECTION_USER_INFO_CASES)
def test_client_address_span_attribute_data_collection(
    tornado_testcase, sentry_init, capture_items, data_collection, expect_ip
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", ChildSpanHandler)]))
    client.fetch("/hi")

    sentry_sdk.flush()

    (server_span,) = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN)
        == "auto.http.tornado"
    ]

    if expect_ip:
        assert server_span["attributes"][ATTRIBUTE.CLIENT_ADDRESS] == "127.0.0.1"
    else:
        assert ATTRIBUTE.CLIENT_ADDRESS not in server_span["attributes"]


@pytest.mark.parametrize(
    "forwarded_for, host_header, is_localhost",
    [
        pytest.param(None, None, True, id="loopback-ip"),
        pytest.param(
            "93.184.216.34", "localhost:8080", True, id="localhost-host-header"
        ),
        pytest.param("93.184.216.34", "example.com", False, id="non-local"),
    ],
)
def test_is_localhost_span_attribute(
    tornado_testcase,
    sentry_init,
    capture_items,
    forwarded_for,
    host_header,
    is_localhost,
):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", ChildSpanHandler)]))
    headers = {}
    if forwarded_for:
        headers["X-Forwarded-For"] = forwarded_for
    if host_header:
        headers["Host"] = host_header
    client.fetch("/hi", headers=headers if headers else None)

    sentry_sdk.flush()

    child_spans = [item.payload for item in items if not item.payload.get("is_segment")]
    server_spans = [item.payload for item in items if item.payload.get("is_segment")]

    assert len(server_spans) == 1
    assert len(child_spans) == 1

    assert server_spans[0]["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] == is_localhost
    assert child_spans[0]["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] == is_localhost


def test_user_agent_attribute(tornado_testcase, sentry_init, capture_items):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = tornado_testcase(Application([(r"/hi", ChildSpanHandler)]))
    client.fetch("/hi", headers={"User-Agent": "TestBrowser/1.0"})

    sentry_sdk.flush()

    child_spans = [item.payload for item in items if not item.payload.get("is_segment")]
    server_spans = [item.payload for item in items if item.payload.get("is_segment")]

    assert len(server_spans) == 1
    assert len(child_spans) == 1

    assert (
        server_spans[0]["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL]
        == "TestBrowser/1.0"
    )
    assert (
        child_spans[0]["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL] == "TestBrowser/1.0"
    )


@pytest.mark.parametrize(
    "data_collection, expect_remote_addr", DATA_COLLECTION_REMOTE_ADDR_CASES
)
def test_remote_addr_data_collection(
    tornado_testcase, sentry_init, capture_events, data_collection, expect_remote_addr
):
    sentry_init(integrations=[TornadoIntegration()], data_collection=data_collection)
    events = capture_events()
    client = tornado_testcase(Application([(r"/hi", CrashingHandler)]))

    response = client.fetch("/hi")
    assert response.code == 500

    (event,) = events
    if expect_remote_addr:
        assert event["request"]["env"] == {"REMOTE_ADDR": "127.0.0.1"}
    else:
        assert "env" not in event["request"]


def test_ignore_spans_request_attributes(tornado_testcase, sentry_init, capture_items):
    sentry_init(
        integrations=[TornadoIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[{"attributes": {ATTRIBUTE.URL_PATH: "/health"}}],
    )

    items = capture_items("span")

    client = tornado_testcase(
        Application([(r"/health", HelloHandler), (r"/hi", HelloHandler)])
    )
    assert client.fetch("/health").code == 200
    assert client.fetch("/hi").code == 200

    sentry_sdk.flush()

    server_spans = [item.payload for item in items if item.payload["is_segment"]]
    assert len(server_spans) == 1
    assert server_spans[0]["attributes"][ATTRIBUTE.URL_PATH] == "/hi"
