import socket

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.integrations.socket import SocketIntegration
from tests.conftest import create_mock_http_server

PORT = create_mock_http_server()


def test_getaddrinfo_trace(sentry_init, capture_items):
    sentry_init(
        integrations=[SocketIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="root"):
        socket.getaddrinfo("localhost", PORT)

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    dns_span, _root = spans

    assert dns_span["attributes"][ATTRIBUTE.SENTRY_OP] == "socket.dns"
    assert dns_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.socket.socket"
    assert dns_span["name"] == f"localhost:{PORT}"
    assert dns_span["attributes"][ATTRIBUTE.SERVER_ADDRESS] == "localhost"
    assert dns_span["attributes"][ATTRIBUTE.SERVER_PORT] == PORT


def test_create_connection_trace(sentry_init, capture_items):
    timeout = 10

    sentry_init(
        integrations=[SocketIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="root"):
        socket.create_connection(("localhost", PORT), timeout, None).close()

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    # as getaddrinfo gets called in create_connection it should also contain a dns span
    # spans finish in order: dns (inner) ends first, connect ends, then root
    dns_span, connect_span, _root = spans

    assert connect_span["attributes"][ATTRIBUTE.SENTRY_OP] == "socket.connection"
    assert connect_span["name"] == f"localhost:{PORT}"
    assert connect_span["attributes"][ATTRIBUTE.SERVER_ADDRESS] == "localhost"
    assert connect_span["attributes"][ATTRIBUTE.SERVER_PORT] == PORT

    assert dns_span["attributes"][ATTRIBUTE.SENTRY_OP] == "socket.dns"
    assert dns_span["name"] == f"localhost:{PORT}"
    assert dns_span["attributes"][ATTRIBUTE.SERVER_ADDRESS] == "localhost"
    assert dns_span["attributes"][ATTRIBUTE.SERVER_PORT] == PORT


def test_span_origin(sentry_init, capture_items):
    sentry_init(
        integrations=[SocketIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="foo"):
        socket.create_connection(("localhost", PORT), 1, None).close()

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    dns_span, connect_span, _root = spans

    assert connect_span["attributes"][ATTRIBUTE.SENTRY_OP] == "socket.connection"
    assert connect_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.socket.socket"

    assert dns_span["attributes"][ATTRIBUTE.SENTRY_OP] == "socket.dns"
    assert dns_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.socket.socket"


def test_ignore_spans_server_attributes(sentry_init, capture_items):
    sentry_init(
        integrations=[SocketIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[{"attributes": {ATTRIBUTE.SERVER_PORT: PORT}}],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="root"):
        socket.getaddrinfo("localhost", PORT)
        socket.create_connection(("localhost", PORT), 10, None).close()

    sentry_sdk.flush()

    (root,) = [item.payload for item in items]
    assert root["name"] == "root"
