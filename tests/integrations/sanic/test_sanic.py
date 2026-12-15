import asyncio
import contextlib
import os
import random
import sys
from unittest.mock import Mock

import pytest
from sanic import Sanic, request, response
from sanic import __version__ as SANIC_VERSION_RAW
from sanic.exceptions import SanicException
from sanic.response import HTTPResponse
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.integrations.sanic import SanicIntegration
from sentry_sdk.traces import SegmentNameSource
from tests.conftest import get_free_port
from tests.integrations.utils import (
    DATA_COLLECTION_REMOTE_ADDR_CASES,
    DATA_COLLECTION_USER_INFO_CASES,
)

try:
    from sanic_testing import TestManager
except ImportError:
    TestManager = None

try:
    from sanic_testing.reusable import ReusableClient
except ImportError:
    ReusableClient = None

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Optional

SANIC_VERSION = tuple(map(int, SANIC_VERSION_RAW.split(".")))


@pytest.fixture
def app():
    if SANIC_VERSION < (19,):
        """
        Older Sanic versions 0.8 and 18 bind to the same fixed port which
        creates problems when we run tests concurrently.
        """
        old_test_client = Sanic.test_client.__get__

        def new_test_client(self):
            client = old_test_client(self, Sanic)
            client.port += os.getpid() % 100
            return client

        Sanic.test_client = property(new_test_client)

    if SANIC_VERSION >= (20, 12) and SANIC_VERSION < (22, 6):
        # Some builds (20.12.0 introduced and 22.6.0 removed again) have a feature where the instance is stored in an internal class
        # registry for later retrieval, and so add register=False to disable that
        sanic_app = Sanic("Test", register=False)
    else:
        sanic_app = Sanic("Test")

    if TestManager is not None:
        TestManager(sanic_app)

    @sanic_app.route("/message")
    def hi(request):
        capture_message("hi")
        return response.text("ok")

    @sanic_app.route("/message/<message_id>")
    def hi_with_id(request, message_id):
        capture_message("hi with id")
        return response.text("ok with id")

    @sanic_app.route("/500")
    def fivehundred(_):
        1 / 0

    return sanic_app


def get_client(app):
    @contextlib.contextmanager
    def simple_client(app):
        yield app.test_client

    if ReusableClient is not None:

        @contextlib.contextmanager
        def reusable_client(app):
            client = ReusableClient(app, port=get_free_port())
            client.__enter__()
            try:
                yield client
            finally:
                client.__exit__(None, None, None)

        return reusable_client(app)
    else:
        return simple_client(app)


def test_request_data(sentry_init, app, capture_events):
    sentry_init(integrations=[SanicIntegration()])
    events = capture_events()

    c = get_client(app)
    with c as client:
        _, response = client.get("/message?foo=bar")
        assert response.status == 200

    (event,) = events
    assert event["transaction"] == "hi"
    assert event["request"]["env"] == {"REMOTE_ADDR": ""}
    assert set(event["request"]["headers"]) >= {
        "accept",
        "accept-encoding",
        "host",
        "user-agent",
    }
    assert event["request"]["query_string"] == "foo=bar"
    assert event["request"]["url"].endswith("/message")
    assert event["request"]["method"] == "GET"

    # Assert that state is not leaked
    events.clear()
    capture_message("foo")
    (event,) = events

    assert "request" not in event
    assert "transaction" not in event


@pytest.mark.parametrize(
    "url,expected_transaction,expected_source",
    [
        ("/message", "hi", "component"),
        ("/message/123456", "hi_with_id", "component"),
    ],
)
def test_transaction_name(
    sentry_init, app, capture_events, url, expected_transaction, expected_source
):
    sentry_init(integrations=[SanicIntegration()])
    events = capture_events()

    c = get_client(app)
    with c as client:
        _, response = client.get(url)
        assert response.status == 200

    (event,) = events
    assert event["transaction"] == expected_transaction
    assert event["transaction_info"] == {"source": expected_source}


def test_errors(sentry_init, app, capture_events):
    sentry_init(integrations=[SanicIntegration()])
    events = capture_events()

    @app.route("/error")
    def myerror(request):
        raise ValueError("oh no")

    c = get_client(app)
    with c as client:
        _, response = client.get("/error")
        assert response.status == 500

    (event,) = events
    assert event["transaction"] == "myerror"
    (exception,) = event["exception"]["values"]

    assert exception["type"] == "ValueError"
    assert exception["value"] == "oh no"
    assert any(
        frame["filename"].endswith("test_sanic.py")
        for frame in exception["stacktrace"]["frames"]
    )


def test_bad_request_not_captured(sentry_init, app, capture_events):
    sentry_init(integrations=[SanicIntegration()])
    events = capture_events()

    @app.route("/")
    def index(request):
        raise SanicException("...", status_code=400)

    c = get_client(app)
    with c as client:
        _, response = client.get("/")
        assert response.status == 400

    assert not events


def test_error_in_errorhandler(sentry_init, app, capture_events):
    sentry_init(integrations=[SanicIntegration()])
    events = capture_events()

    @app.route("/error")
    def myerror(request):
        raise ValueError("oh no")

    @app.exception(ValueError)
    def myhandler(request, exception):
        1 / 0

    c = get_client(app)
    with c as client:
        _, response = client.get("/error")
        assert response.status == 500

    event1, event2 = events

    (exception,) = event1["exception"]["values"]
    assert exception["type"] == "ValueError"
    assert any(
        frame["filename"].endswith("test_sanic.py")
        for frame in exception["stacktrace"]["frames"]
    )

    exception = event2["exception"]["values"][-1]
    assert exception["type"] == "ZeroDivisionError"
    assert any(
        frame["filename"].endswith("test_sanic.py")
        for frame in exception["stacktrace"]["frames"]
    )


def test_concurrency(sentry_init, app):
    """
    Make sure we instrument Sanic in a way where request data does not leak
    between request handlers. This test also implicitly tests our concept of
    how async code should be instrumented, so if it breaks it likely has
    ramifications for other async integrations and async usercode.

    We directly call the request handler instead of using Sanic's test client
    because that's the only way we could reproduce leakage with such a low
    amount of concurrent tasks.
    """
    sentry_init(integrations=[SanicIntegration()])

    @app.route("/context-check/<i>")
    async def context_check(request, i):
        scope = sentry_sdk.get_isolation_scope()
        scope.set_tag("i", i)

        await asyncio.sleep(random.random())

        scope = sentry_sdk.get_isolation_scope()
        assert scope._tags["i"] == i

        return response.text("ok")

    async def task(i):
        responses = []

        kwargs = {
            "url_bytes": "http://localhost/context-check/{i}".format(i=i).encode(
                "ascii"
            ),
            "headers": {},
            "version": "1.1",
            "method": "GET",
            "transport": Mock(spec=["get_extra_info"]),
        }

        if SANIC_VERSION >= (19,):
            kwargs["app"] = app

        if SANIC_VERSION >= (21, 3):

            class MockAsyncStreamer:
                def __init__(self, request_body):
                    self.request_body = request_body
                    self.iter = iter(self.request_body)

                    if SANIC_VERSION >= (21, 12):
                        self.response = None
                        self.stage = Mock()
                    else:
                        self.response = b"success"

                def respond(self, response):
                    responses.append(response)
                    patched_response = HTTPResponse()
                    return patched_response

                def __aiter__(self):
                    return self

                async def __anext__(self):
                    try:
                        return next(self.iter)
                    except StopIteration:
                        raise StopAsyncIteration

            patched_request = request.Request(**kwargs)
            patched_request.stream = MockAsyncStreamer([b"hello", b"foo"])

            if SANIC_VERSION >= (21, 9):
                await app.dispatch(
                    "http.lifecycle.request",
                    context={"request": patched_request},
                    inline=True,
                )

            await app.handle_request(
                patched_request,
            )
        else:
            await app.handle_request(
                request.Request(**kwargs),
                write_callback=responses.append,
                stream_callback=responses.append,
            )

        (r,) = responses
        assert r.status == 200

    async def runner():
        if SANIC_VERSION >= (21, 3):
            if SANIC_VERSION >= (21, 9):
                await app._startup()
            else:
                try:
                    app.router.reset()
                    app.router.finalize()
                except AttributeError:
                    ...
        await asyncio.gather(*(task(i) for i in range(1000)))

    if sys.version_info < (3, 7):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(runner())
    else:
        asyncio.run(runner())

    scope = sentry_sdk.get_isolation_scope()
    assert not scope._tags


class TransactionTestConfig:
    """
    Data class to store configurations for each performance transaction test run, including
    both the inputs and relevant expected results.
    """

    def __init__(
        self,
        url: str,
        expected_status: int,
        expected_transaction_name: "Optional[str]",
        expected_source: "Optional[str]" = None,
    ) -> None:
        """
        expected_transaction_name of None indicates we expect to not receive a transaction
        """
        self.url = url
        self.expected_status = expected_status
        self.expected_transaction_name = expected_transaction_name
        self.expected_source = expected_source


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
    "test_config",
    [
        TransactionTestConfig(
            # Transaction for successful page load
            url="/message",
            expected_status=200,
            expected_transaction_name="hi",
            expected_source=SegmentNameSource.COMPONENT,
        ),
        TransactionTestConfig(
            # Transaction for successful page load with query string
            url="/message?foo=bar",
            expected_status=200,
            expected_transaction_name="hi",
            expected_source=SegmentNameSource.COMPONENT,
        ),
        TransactionTestConfig(
            # Transaction still recorded when we have an internal server error
            url="/500",
            expected_status=500,
            expected_transaction_name="fivehundred",
            expected_source=SegmentNameSource.COMPONENT,
        ),
        TransactionTestConfig(
            # We should get transactions for 404 errors
            url="/404",
            expected_status=404,
            expected_transaction_name="/404",
            expected_source=SegmentNameSource.URL,
        ),
    ],
)
def test_transactions(
    test_config: "TransactionTestConfig",
    sentry_init: "Any",
    app: "Any",
    capture_items: "Any",
    data_collection: "Any",
    expect_query: bool,
) -> None:
    # Init the SanicIntegration with the desired arguments
    sentry_init(
        integrations=[SanicIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    # Make request to the desired URL
    c = get_client(app)
    with c as client:
        _, response = client.get(test_config.url)
        assert response.status == test_config.expected_status

    sentry_sdk.flush()

    segments = [
        i.payload
        for i in items
        if i.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN) == "auto.http.sanic"
        and i.payload["is_segment"]
    ]
    assert len(segments) <= 1
    (segment, *_) = [*segments, None]

    assert (segment is None) == (test_config.expected_transaction_name is None)

    if segment is not None:
        assert segment["name"] == test_config.expected_transaction_name
        assert (
            segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE]
            == test_config.expected_source
        )

        attrs = segment["attributes"]
        assert attrs[ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
        assert attrs[ATTRIBUTE.NETWORK_PROTOCOL_NAME] == "http"
        header_keys = {
            key[len("http.request.header.") :]
            for key in attrs
            if key.startswith("http.request.header.")
        }
        assert header_keys >= {"accept", "accept-encoding", "host", "user-agent"}
        assert attrs[ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == test_config.expected_status
        assert segment["status"] == (
            "error" if test_config.expected_status >= 400 else "ok"
        )

        expected_url = (
            test_config.url if expect_query else test_config.url.split("?", 1)[0]
        )
        assert attrs[ATTRIBUTE.URL_FULL].endswith(expected_url)
        assert attrs[ATTRIBUTE.URL_PATH] == test_config.url.split("?")[0]
        if "?" in test_config.url:
            if expect_query:
                assert attrs[ATTRIBUTE.HTTP_QUERY] == test_config.url.split("?", 1)[1]
            else:
                assert ATTRIBUTE.HTTP_QUERY not in attrs


def test_span_origin(sentry_init, app, capture_items):
    sentry_init(
        integrations=[SanicIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        client.get("/message?foo=bar")

    sentry_sdk.flush()

    (segment,) = [
        i.payload
        for i in items
        if i.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN) == "auto.http.sanic"
    ]
    assert segment["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.sanic"


@pytest.mark.parametrize("data_collection, expect_ip", DATA_COLLECTION_USER_INFO_CASES)
def test_user_ip_address_on_all_spans(
    sentry_init, app, capture_items, data_collection, expect_ip
):
    app.config.FORWARDED_SECRET = "test"

    @app.route("/child-span")
    def child_span_handler(request):
        with sentry_sdk.start_span(name="child-span"):
            pass
        return response.text("ok")

    sentry_init(
        integrations=[SanicIntegration()],
        default_integrations=False,
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        client.get(
            "/child-span",
            headers={"Forwarded": "for=127.0.0.1;secret=test"},
        )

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
    sentry_init, app, capture_items, data_collection, expect_ip
):
    app.config.FORWARDED_SECRET = "test"

    sentry_init(
        integrations=[SanicIntegration()],
        default_integrations=False,
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        client.get(
            "/message",
            headers={"Forwarded": "for=127.0.0.1;secret=test"},
        )

    sentry_sdk.flush()

    (server_span,) = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN) == "auto.http.sanic"
    ]

    if expect_ip:
        assert server_span["attributes"][ATTRIBUTE.CLIENT_ADDRESS] == "127.0.0.1"
    else:
        assert ATTRIBUTE.CLIENT_ADDRESS not in server_span["attributes"]


_QUERY_PARAM_DATA_COLLECTION_CASES = [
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
    sentry_init, app, capture_items, data_collection, expected_query
):
    sentry_init(
        integrations=[SanicIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        _, response = client.get("/message?toy=tennisball&color=red&auth=secret")
        assert response.status == 200

    sentry_sdk.flush()

    (server_span,) = [
        i.payload
        for i in items
        if i.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN) == "auto.http.sanic"
        and i.payload["is_segment"]
    ]

    if expected_query is None:
        assert ATTRIBUTE.HTTP_QUERY not in server_span["attributes"]
        assert server_span["attributes"][ATTRIBUTE.URL_FULL].endswith("/message")
        assert server_span["attributes"][ATTRIBUTE.URL_PATH].endswith("/message")
    else:
        assert server_span["attributes"][ATTRIBUTE.HTTP_QUERY] == expected_query
        assert server_span["attributes"][ATTRIBUTE.URL_FULL].endswith(
            f"/message?{expected_query}"
        )
        assert server_span["attributes"][ATTRIBUTE.URL_PATH].endswith("/message")


@pytest.mark.parametrize(
    "data_collection, expected_query", _QUERY_PARAM_DATA_COLLECTION_CASES
)
def test_url_query_data_collection_event_processor(
    sentry_init, app, capture_events, data_collection, expected_query
):
    sentry_init(integrations=[SanicIntegration()], data_collection=data_collection)

    events = capture_events()

    c = get_client(app)
    with c as client:
        _, response = client.get("/message?toy=tennisball&color=red&auth=secret")
        assert response.status == 200

    (event,) = events

    assert event["request"]["url"].endswith("/message")
    assert event["request"]["method"] == "GET"
    if expected_query is None:
        assert "query_string" not in event["request"]
    else:
        assert event["request"]["query_string"] == expected_query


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
    sentry_init, app, capture_events, data_collection, expect_body
):
    sentry_init(
        integrations=[SanicIntegration()],
        data_collection=data_collection,
    )

    data = {"hey": 42}

    @app.route("/body", methods=["POST"])
    def body_handler(request):
        capture_message("hi")
        return response.text("ok")

    events = capture_events()

    c = get_client(app)
    with c as client:
        _, http_response = client.post("/body", json=data)
        assert http_response.status == 200

    (event,) = events

    if expect_body:
        assert event["request"]["data"] == data
    else:
        assert "data" not in event["request"]


def test_oversized_request_body_not_annotated_data_collection(
    sentry_init, app, capture_events
):
    """
    The gating happens before the size check, so an oversized body is dropped
    outright instead of being reported as removed because of the size limit.
    """
    sentry_init(
        integrations=[SanicIntegration()],
        max_request_body_size="small",
        data_collection={"http_bodies": []},
    )

    @app.route("/oversized", methods=["POST"])
    def oversized_handler(request):
        capture_message("hi")
        return response.text("ok")

    events = capture_events()

    c = get_client(app)
    with c as client:
        _, http_response = client.post("/oversized", data="a" * 2000)
        assert http_response.status == 200

    (event,) = events

    assert "data" not in event["request"]
    assert "data" not in event.get("_meta", {}).get("request", {})


@pytest.mark.parametrize(
    "data_collection, expect_remote_addr", DATA_COLLECTION_REMOTE_ADDR_CASES
)
def test_remote_addr_data_collection(
    sentry_init, app, capture_events, data_collection, expect_remote_addr
):
    sentry_init(integrations=[SanicIntegration()], data_collection=data_collection)
    events = capture_events()

    c = get_client(app)
    with c as client:
        _, response = client.get("/message")
        assert response.status == 200

    (event,) = events
    if expect_remote_addr:
        assert event["request"]["env"] == {"REMOTE_ADDR": ""}
    else:
        assert "env" not in event["request"]


@pytest.mark.parametrize(
    "forwarded_for, host_header, is_localhost",
    [
        # Loopback IP
        ("127.0.0.1", "example.com", True),
        # IPv6 loopback (quoted brackets per RFC 7239)
        ('"[::1]"', "example.com", True),
        # Localhost host header with non-local IP
        ("203.0.113.50", "localhost:8000", True),
        # Non-local everything
        ("203.0.113.50", "example.com", False),
    ],
)
def test_is_localhost_span_attribute(
    sentry_init, app, capture_items, forwarded_for, host_header, is_localhost
):
    app.config.FORWARDED_SECRET = "test"

    @app.route("/child-span")
    def child_span_handler_localhost(request):
        with sentry_sdk.start_span(name="child-span"):
            pass
        return response.text("ok")

    sentry_init(
        integrations=[SanicIntegration()],
        default_integrations=False,
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        client.get(
            "/child-span",
            headers={
                "Forwarded": f"for={forwarded_for};secret=test",
                "Host": host_header,
            },
        )

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    assert server_span["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] is is_localhost
    assert child_span["attributes"][ATTRIBUTE.SENTRY_IS_LOCALHOST] is is_localhost


def test_user_agent_attribute(sentry_init, app, capture_items):
    @app.route("/child-span")
    def child_span_handler_ua(request):
        with sentry_sdk.start_span(name="child-span"):
            pass
        return response.text("ok")

    sentry_init(
        integrations=[SanicIntegration()],
        default_integrations=False,
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        client.get(
            "/child-span",
            headers={"User-Agent": "TestBrowser/1.0"},
        )

    sentry_sdk.flush()

    child_span, server_span = [item.payload for item in items]

    assert server_span["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL] == "TestBrowser/1.0"
    assert child_span["attributes"][ATTRIBUTE.USER_AGENT_ORIGINAL] == "TestBrowser/1.0"


def test_ignore_spans_request_attributes(sentry_init, app, capture_items):
    sentry_init(
        integrations=[SanicIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[{"attributes": {ATTRIBUTE.URL_PATH: "/message/ignored"}}],
    )

    items = capture_items("span")

    c = get_client(app)
    with c as client:
        _, response = client.get("/message/ignored")
        assert response.status == 200
        _, response = client.get("/message/kept")
        assert response.status == 200

    sentry_sdk.flush()

    segments = [
        i.payload
        for i in items
        if i.payload["attributes"].get(ATTRIBUTE.SENTRY_ORIGIN) == "auto.http.sanic"
        and i.payload["is_segment"]
    ]
    assert len(segments) == 1
    assert segments[0]["attributes"][ATTRIBUTE.URL_PATH] == "/message/kept"
