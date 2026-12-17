import asyncio
import logging
import os
import pickle
import socket
import sys
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest

try:
    import httpcore
except (ImportError, ModuleNotFoundError):
    httpcore = None  # type: ignore[assignment]

try:
    import gevent  # noqa: F401

    running_under_gevent = True
except ImportError:
    running_under_gevent = False

skip_under_gevent = pytest.mark.skipif(
    running_under_gevent, reason="Async tests not compatible with gevent"
)

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import (
    Client,
    add_breadcrumb,
    capture_message,
    isolation_scope,
)
from sentry_sdk._compat import PY38
from sentry_sdk.envelope import Envelope, Item, PayloadRef, parse_json
from sentry_sdk.integrations.asyncio import AsyncioIntegration
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger_for_events
from sentry_sdk.transport import (
    KEEP_ALIVE_SOCKET_OPTIONS,
    AsyncHttpTransport,
    _parse_rate_limits,
)

server = None


def _make_async_transport_options(**overrides):
    defaults = {
        "dsn": "https://foo@sentry.io/123",
        "transport": None,
        "_experiments": {"transport_async": True},
        "integrations": [AsyncioIntegration()],
        "send_client_reports": True,
        "transport_queue_size": 100,
        "keep_alive": False,
        "socket_options": None,
        "ca_certs": None,
        "cert_file": None,
        "key_file": None,
        "http_proxy": None,
        "https_proxy": None,
        "proxy_headers": None,
    }
    defaults.update(overrides)
    return defaults


@pytest.fixture(scope="module", autouse=True)
def make_capturing_server(request, wsgi_capturing_server):
    global server
    server = wsgi_capturing_server
    server.start()
    request.addfinalizer(server.stop)


@pytest.fixture
def capturing_server():
    global server
    server.clear_captured()
    return server


@pytest.fixture
def make_client(request, capturing_server):
    def inner(**kwargs):
        return Client(
            "http://foobar@{}/132".format(capturing_server.url[len("http://") :]),
            **kwargs,
        )

    return inner


# The compression-relevant dimensions (level x algo x http2) are fully
# crossed; debug, flush method and pickling are rotated through the cases
# so every value of every dimension is still exercised.
#
# (debug, client_flush_method, use_pickle, compression_level, compression_algo, http2)
if PY38:
    _transport_works_cases = [
        (True, "close", True, None, "gzip", True),
        (False, "flush", True, None, "gzip", False),
        (True, "close", False, None, "br", True),
        (False, "flush", False, None, "br", False),
        (True, "close", True, None, "zstd", True),
        (False, "flush", True, None, "zstd", False),
        (True, "close", True, None, "<invalid>", True),
        (False, "flush", True, None, "<invalid>", False),
        (True, "close", False, None, None, True),
        (False, "flush", False, None, None, False),
        (True, "close", True, 0, "gzip", True),
        (False, "flush", True, 0, "gzip", False),
        (True, "close", False, 0, "br", True),
        (False, "flush", False, 0, "br", False),
        (True, "close", False, 0, "zstd", True),
        (False, "flush", False, 0, "zstd", False),
        (True, "close", True, 0, "<invalid>", True),
        (False, "flush", True, 0, "<invalid>", False),
        (True, "close", False, 0, None, True),
        (False, "flush", False, 0, None, False),
        (True, "close", True, 9, "gzip", True),
        (False, "flush", True, 9, "gzip", False),
        (True, "close", False, 9, "br", True),
        (False, "flush", False, 9, "br", False),
        (True, "close", True, 9, "zstd", True),
        (False, "flush", True, 9, "zstd", False),
        (True, "close", True, 9, "<invalid>", True),
        (False, "flush", True, 9, "<invalid>", False),
        (True, "close", False, 9, None, True),
        (False, "flush", False, 9, None, False),
    ]
else:
    _transport_works_cases = [
        (True, "close", True, None, "gzip", False),
        (False, "flush", True, None, "br", False),
        (True, "close", False, None, "zstd", False),
        (True, "close", False, None, "<invalid>", False),
        (False, "flush", False, None, None, False),
        (True, "close", True, 0, "gzip", False),
        (False, "flush", True, 0, "br", False),
        (True, "close", False, 0, "zstd", False),
        (True, "close", False, 0, "<invalid>", False),
        (False, "flush", False, 0, None, False),
        (True, "close", True, 9, "gzip", False),
        (False, "flush", True, 9, "br", False),
        (True, "close", False, 9, "zstd", False),
        (True, "close", False, 9, "<invalid>", False),
        (False, "flush", False, 9, None, False),
    ]


@pytest.mark.parametrize(
    "debug,client_flush_method,use_pickle,compression_level,compression_algo,http2",
    _transport_works_cases,
)
def test_transport_works(
    capturing_server,
    request,
    capsys,
    caplog,
    debug,
    make_client,
    client_flush_method,
    use_pickle,
    compression_level,
    compression_algo,
    http2,
):
    caplog.set_level(logging.DEBUG)

    experiments = {}

    if http2:
        experiments["transport_http2"] = True

    client = make_client(
        debug=debug,
        transport_compression=compression_algo,
        transport_compression_level=compression_level,
        _experiments=experiments,
    )

    if use_pickle:
        client = pickle.loads(pickle.dumps(client))

    sentry_sdk.get_global_scope().set_client(client)
    request.addfinalizer(lambda: sentry_sdk.get_global_scope().set_client(None))

    add_breadcrumb(
        level="info", message="i like bread", timestamp=datetime.now(timezone.utc)
    )
    capture_message("löl")

    getattr(client, client_flush_method)()

    out, err = capsys.readouterr()
    assert not err and not out
    assert capturing_server.captured
    should_compress = (
        # default is to compress with zstd or brotli if available, gzip otherwise
        (compression_level is None)
        or (
            # setting compression level to 0 means don't compress
            compression_level > 0
        )
    ) and (
        # if we couldn't resolve to a known algo, we don't compress
        compression_algo != "<invalid>"
    )

    assert capturing_server.captured[0].compressed == should_compress

    assert any("Sending envelope" in record.msg for record in caplog.records) == debug


@pytest.mark.parametrize(
    "options,expected_content_encoding",
    [
        ({}, "zstd"),
        ({"transport_compression": "gzip"}, "gzip"),
        ({"transport_compression_level": 6}, "gzip"),
        ({"transport_compression": False}, None),
        ({"transport_compression": "zstd", "transport_compression_level": 0}, None),
    ],
)
def test_transport_compression_defaults_to_zstd(
    capturing_server, request, make_client, options, expected_content_encoding
):
    pytest.importorskip("compression.zstd")

    client = make_client(**options)
    sentry_sdk.get_global_scope().set_client(client)
    request.addfinalizer(lambda: sentry_sdk.get_global_scope().set_client(None))

    capture_message("löl")
    client.flush()

    assert capturing_server.captured[0].content_encoding == expected_content_encoding
    assert capturing_server.captured[0].envelope.get_event()["message"] == "löl"


@pytest.mark.parametrize(
    "options,expected_content_encoding",
    [
        ({"_experiments": {"transport_compression_algo": "gzip"}}, "gzip"),
        ({"_experiments": {"transport_compression_level": 0}}, None),
        ({"_experiments": {"transport_zlib_compression_level": 6}}, "gzip"),
        (
            {
                "transport_compression": False,
                "_experiments": {"transport_compression_algo": "gzip"},
            },
            None,
        ),
        (
            {
                "transport_compression_level": 0,
                "_experiments": {"transport_compression_level": 9},
            },
            None,
        ),
    ],
)
def test_transport_compression_experiments_are_deprecated(
    capturing_server, request, make_client, options, expected_content_encoding
):
    with pytest.warns(DeprecationWarning, match="transport_compression"):
        client = make_client(**options)
    sentry_sdk.get_global_scope().set_client(client)
    request.addfinalizer(lambda: sentry_sdk.get_global_scope().set_client(None))

    capture_message("löl")
    client.flush()

    assert capturing_server.captured[0].content_encoding == expected_content_encoding


@pytest.mark.parametrize(
    "num_pools,expected_num_pools",
    (
        (None, 2),
        (10, 10),
    ),
)
def test_transport_num_pools(make_client, num_pools, expected_num_pools):
    _experiments = {}
    if num_pools is not None:
        _experiments["transport_num_pools"] = num_pools

    client = make_client(_experiments=_experiments)

    options = client.transport._get_pool_options()
    assert options["num_pools"] == expected_num_pools


@pytest.mark.parametrize(
    "http2", [True, False] if sys.version_info >= (3, 8) else [False]
)
def test_two_way_ssl_authentication(make_client, http2):
    _experiments = {}
    if http2:
        _experiments["transport_http2"] = True

    current_dir = os.path.dirname(__file__)
    cert_file = f"{current_dir}/test.pem"
    key_file = f"{current_dir}/test.key"
    client = make_client(
        cert_file=cert_file,
        key_file=key_file,
        _experiments=_experiments,
    )
    options = client.transport._get_pool_options()

    if http2:
        assert options["ssl_context"] is not None
    else:
        assert options["cert_file"] == cert_file
        assert options["key_file"] == key_file


def test_socket_options(make_client):
    socket_options = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        (socket.SOL_TCP, socket.TCP_KEEPINTVL, 10),
        (socket.SOL_TCP, socket.TCP_KEEPCNT, 6),
    ]

    client = make_client(socket_options=socket_options)

    options = client.transport._get_pool_options()
    assert options["socket_options"] == socket_options


def test_keep_alive_true(make_client):
    client = make_client(keep_alive=True)

    options = client.transport._get_pool_options()
    assert options["socket_options"] == KEEP_ALIVE_SOCKET_OPTIONS


def test_keep_alive_on_by_default(make_client):
    client = make_client()
    options = client.transport._get_pool_options()
    assert "socket_options" not in options


def test_default_timeout(make_client):
    client = make_client()

    options = client.transport._get_pool_options()
    assert "timeout" in options
    assert options["timeout"].total == client.transport.TIMEOUT


@pytest.mark.skipif(not PY38, reason="HTTP2 libraries are only available in py3.8+")
def test_default_timeout_http2(make_client):
    client = make_client(_experiments={"transport_http2": True})

    with mock.patch(
        "sentry_sdk.transport.httpcore.ConnectionPool.request",
        return_value=httpcore.Response(200),
    ) as request_mock:
        sentry_sdk.get_global_scope().set_client(client)
        capture_message("hi")
        client.flush()

    request_mock.assert_called_once()
    assert request_mock.call_args.kwargs["extensions"] == {
        "timeout": {
            "pool": client.transport.TIMEOUT,
            "connect": client.transport.TIMEOUT,
            "write": client.transport.TIMEOUT,
            "read": client.transport.TIMEOUT,
        }
    }


@pytest.mark.skipif(not PY38, reason="HTTP2 libraries are only available in py3.8+")
def test_http2_with_https_dsn(make_client):
    client = make_client(_experiments={"transport_http2": True})
    client.transport.parsed_dsn.scheme = "https"
    options = client.transport._get_pool_options()
    assert options["http2"] is True


@pytest.mark.skipif(not PY38, reason="HTTP2 libraries are only available in py3.8+")
def test_no_http2_with_http_dsn(make_client):
    client = make_client(_experiments={"transport_http2": True})
    client.transport.parsed_dsn.scheme = "http"
    options = client.transport._get_pool_options()
    assert options["http2"] is False


def test_socket_options_override_keep_alive(make_client):
    socket_options = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        (socket.SOL_TCP, socket.TCP_KEEPINTVL, 10),
        (socket.SOL_TCP, socket.TCP_KEEPCNT, 6),
    ]

    client = make_client(socket_options=socket_options, keep_alive=False)

    options = client.transport._get_pool_options()
    assert options["socket_options"] == socket_options


def test_socket_options_merge_with_keep_alive(make_client):
    socket_options = [
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 42),
        (socket.SOL_TCP, socket.TCP_KEEPINTVL, 42),
    ]

    client = make_client(socket_options=socket_options, keep_alive=True)

    options = client.transport._get_pool_options()
    try:
        assert options["socket_options"] == [
            (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 42),
            (socket.SOL_TCP, socket.TCP_KEEPINTVL, 42),
            (socket.SOL_TCP, socket.TCP_KEEPIDLE, 45),
            (socket.SOL_TCP, socket.TCP_KEEPCNT, 6),
        ]
    except AttributeError:
        assert options["socket_options"] == [
            (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 42),
            (socket.SOL_TCP, socket.TCP_KEEPINTVL, 42),
            (socket.SOL_TCP, socket.TCP_KEEPCNT, 6),
        ]


def test_socket_options_override_defaults(make_client):
    # If socket_options are set to [], this doesn't mean the user doesn't want
    # any custom socket_options, but rather that they want to disable the urllib3
    # socket option defaults, so we need to set this and not ignore it.
    client = make_client(socket_options=[])

    options = client.transport._get_pool_options()
    assert options["socket_options"] == []


def test_transport_infinite_loop(capturing_server, make_client):
    client = make_client(
        debug=True,
        # Make sure we cannot create events from our own logging
        integrations=[LoggingIntegration(event_level=logging.DEBUG, level=None)],
    )

    # I am not sure why, but "werkzeug" logger makes an INFO log on sending
    # the message "hi" and does creates an infinite loop.
    # Ignoring this for breaking the infinite loop and still we can test
    # that our own log messages (sent from `_IGNORED_LOGGERS`) are not leading
    # to an infinite loop
    ignore_logger_for_events("werkzeug")

    sentry_sdk.get_global_scope().set_client(client)
    with isolation_scope():
        capture_message("hi")
        client.flush()

    assert len(capturing_server.captured) == 1


def test_transport_no_thread_on_shutdown_no_errors(capturing_server, make_client):
    client = make_client()

    # make it seem like the interpreter is shutting down
    with mock.patch(
        "threading.Thread.start",
        side_effect=RuntimeError("can't create new thread at interpreter shutdown"),
    ):
        sentry_sdk.get_global_scope().set_client(client)
        with isolation_scope():
            capture_message("hi")

    # nothing exploded but also no events can be sent anymore
    assert len(capturing_server.captured) == 0


NOW = datetime(2014, 6, 2)


@pytest.mark.parametrize(
    "input,expected",
    [
        # Invalid rate limits
        ("", {}),
        ("invalid", {}),
        (",,,", {}),
        (
            "42::organization, invalid, 4711:foobar;transaction;security:project",
            {
                None: NOW + timedelta(seconds=42),
                "transaction": NOW + timedelta(seconds=4711),
                "security": NOW + timedelta(seconds=4711),
                # Unknown data categories
                "foobar": NOW + timedelta(seconds=4711),
            },
        ),
        (
            "4711:foobar;;transaction:organization",
            {
                "transaction": NOW + timedelta(seconds=4711),
                # Unknown data categories
                "foobar": NOW + timedelta(seconds=4711),
                "": NOW + timedelta(seconds=4711),
            },
        ),
    ],
)
def test_parse_rate_limits(input, expected):
    assert dict(_parse_rate_limits(input, now=NOW)) == expected


def test_envelope_too_large_response(sentry_init, capturing_server, make_client):
    sentry_init()
    client = make_client()

    capturing_server.respond_with(code=413)
    client.capture_event({"type": "error"})
    client.flush()

    # Error and client report payloads
    assert len(capturing_server.captured) == 2
    report = parse_json(capturing_server.captured[-1].envelope.items[0].get_bytes())

    # Client report for error
    assert len(report["discarded_events"]) == 1
    assert {"reason": "send_error", "category": "error", "quantity": 1} in report[
        "discarded_events"
    ]

    capturing_server.clear_captured()


def test_simple_rate_limits(sentry_init, capturing_server, make_client):
    sentry_init()
    client = make_client()
    capturing_server.respond_with(code=429, headers={"Retry-After": "4"})

    client.capture_event({"type": "error"})
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == set([None])

    client.capture_event({"type": "error"})
    client.capture_event({"type": "event"})
    client.flush()

    assert not capturing_server.captured


@pytest.mark.parametrize(
    ("rate_limits_header", "disabled_categories"),
    [
        ("3600:error:organization, 0:error:project", {"error"}),
        ("3600::organization, 0::project", {None}),
    ],
)
def test_shorter_rate_limit_does_not_override_longer_one(
    sentry_init, capturing_server, make_client, rate_limits_header, disabled_categories
):
    sentry_init()
    client = make_client(send_client_reports=False)
    capturing_server.respond_with(
        code=429, headers={"X-Sentry-Rate-Limits": rate_limits_header}
    )

    client.capture_event({"type": "error"})
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == disabled_categories

    client.capture_event({"type": "error"})
    client.capture_event({"type": "event"})
    client.flush()

    assert not capturing_server.captured


@pytest.mark.parametrize("response_code", [200, 429])
def test_data_category_limits(
    sentry_init, capturing_server, response_code, make_client, monkeypatch
):
    sentry_init()
    client = make_client(send_client_reports=False)

    captured_outcomes = []

    def record_lost_event(reason, data_category=None, item=None):
        if data_category is None:
            data_category = item.data_category
        return captured_outcomes.append((reason, data_category))

    monkeypatch.setattr(client.transport, "record_lost_event", record_lost_event)

    capturing_server.respond_with(
        code=response_code,
        headers={"X-Sentry-Rate-Limits": "4711:session:organization"},
    )

    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "123"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == set(["session"])

    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "456"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "789"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    client.flush()

    assert not capturing_server.captured

    client.capture_event({"type": "event"})
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"

    assert captured_outcomes == [
        ("ratelimit_backoff", "session"),
        ("ratelimit_backoff", "session"),
    ]


@pytest.mark.parametrize("response_code", [200, 429])
def test_data_category_limits_reporting(
    sentry_init, capturing_server, response_code, make_client, monkeypatch
):
    sentry_init()
    client = make_client(send_client_reports=True)

    capturing_server.respond_with(
        code=response_code,
        headers={
            "X-Sentry-Rate-Limits": "4711:session:organization, 4711:attachment:organization"
        },
    )

    outcomes_enabled = False
    real_fetch = client.transport._fetch_pending_client_report

    def intercepting_fetch(*args, **kwargs):
        if outcomes_enabled:
            return real_fetch(*args, **kwargs)

    monkeypatch.setattr(
        client.transport, "_fetch_pending_client_report", intercepting_fetch
    )
    # get rid of threading making things hard to track
    monkeypatch.setattr(client.transport._worker, "submit", lambda x: x() or True)

    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "123"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == set(["attachment", "session"])

    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "456"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "789"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    capturing_server.clear_captured()

    # flush out the events but don't flush the client reports
    client.flush()
    client.transport._last_client_report_sent = 0
    outcomes_enabled = True

    with isolation_scope() as scope:
        scope.add_attachment(bytes=b"Hello World", filename="hello.txt")
        client.capture_event({"type": "error"}, scope=scope)
    client.flush()

    # the error goes through (not rate-limited), attachment is dropped;
    # the client report piggybacks on the error envelope
    assert len(capturing_server.captured) == 1
    envelope = capturing_server.captured[0].envelope
    assert envelope.items[0].type == "event"
    assert envelope.items[1].type == "client_report"
    report = parse_json(envelope.items[1].get_bytes())

    discarded_events = report["discarded_events"]

    assert len(discarded_events) == 2
    assert {
        "category": "session",
        "reason": "ratelimit_backoff",
        "quantity": 2,
    } in discarded_events
    assert {
        "category": "attachment",
        "reason": "ratelimit_backoff",
        "quantity": 11,
    } in discarded_events

    capturing_server.clear_captured()

    # send a session (dropped) and a normal error (goes through)
    session_envelope = Envelope()
    session_envelope.add_item(
        Item(payload=PayloadRef(json={"sid": "000"}), type="session")
    )
    client.transport.capture_envelope(session_envelope)
    client.capture_event({"type": "error", "release": "foo"})
    client.flush()

    assert len(capturing_server.captured) == 2

    assert len(capturing_server.captured[0].envelope.items) == 1
    event = capturing_server.captured[0].envelope.items[0].get_event()
    assert event["type"] == "error"
    assert event["release"] == "foo"

    envelope = capturing_server.captured[1].envelope
    assert envelope.items[0].type == "client_report"
    report = parse_json(envelope.items[0].get_bytes())

    discarded_events = report["discarded_events"]
    assert len(discarded_events) == 1
    assert {
        "category": "session",
        "reason": "ratelimit_backoff",
        "quantity": 1,
    } in discarded_events


@pytest.mark.parametrize("response_code", [200, 429])
def test_complex_limits_without_data_category(
    sentry_init, capturing_server, response_code, make_client
):
    sentry_init()
    client = make_client()
    capturing_server.respond_with(
        code=response_code,
        headers={"X-Sentry-Rate-Limits": "4711::organization"},
    )

    client.capture_event({"type": "transaction"})
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == set([None])

    client.capture_event({"type": "transaction"})
    client.capture_event({"type": "transaction"})
    client.capture_event({"type": "event"})
    client.flush()

    assert len(capturing_server.captured) == 0


@pytest.mark.parametrize("response_code", [200, 429])
@pytest.mark.parametrize(
    "item",
    [
        Item(payload=b"{}", type="log"),
        Item(
            type="log",
            content_type="application/vnd.sentry.items.log+json",
            headers={
                "item_count": 2,
            },
            payload=PayloadRef(
                json={
                    "items": [
                        {
                            "body": "This is a 'info' log...",
                            "level": "info",
                            "timestamp": datetime(
                                2025, 1, 1, tzinfo=timezone.utc
                            ).timestamp(),
                            "trace_id": "00000000-0000-0000-0000-000000000000",
                            "attributes": {
                                ATTRIBUTE.SENTRY_ENVIRONMENT: {
                                    "value": "production",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_RELEASE: {
                                    "value": "1.0.0",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SDK_NAME: {
                                    "value": "sentry.python",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SDK_VERSION: {
                                    "value": "2.45.0",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SEVERITY_NUMBER: {
                                    "value": 9,
                                    "type": "integer",
                                },
                                ATTRIBUTE.SENTRY_SEVERITY_TEXT: {
                                    "value": "info",
                                    "type": "string",
                                },
                                ATTRIBUTE.SERVER_ADDRESS: {
                                    "value": "test-server",
                                    "type": "string",
                                },
                            },
                        },
                        {
                            "body": "The recorded value was '2.0'",
                            "level": "warn",
                            "timestamp": datetime(
                                2025, 1, 1, tzinfo=timezone.utc
                            ).timestamp(),
                            "trace_id": "00000000-0000-0000-0000-000000000000",
                            "attributes": {
                                "sentry.message.parameter.float_var": {
                                    "value": 2.0,
                                    "type": "double",
                                },
                                ATTRIBUTE.SENTRY_MESSAGE_TEMPLATE: {
                                    "value": "The recorded value was '{float_var}'",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SDK_NAME: {
                                    "value": "sentry.python",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SDK_VERSION: {
                                    "value": "2.45.0",
                                    "type": "string",
                                },
                                ATTRIBUTE.SERVER_ADDRESS: {
                                    "value": "test-server",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_ENVIRONMENT: {
                                    "value": "production",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_RELEASE: {
                                    "value": "1.0.0",
                                    "type": "string",
                                },
                                ATTRIBUTE.SENTRY_SEVERITY_NUMBER: {
                                    "value": 13,
                                    "type": "integer",
                                },
                                ATTRIBUTE.SENTRY_SEVERITY_TEXT: {
                                    "value": "warn",
                                    "type": "string",
                                },
                            },
                        },
                    ]
                }
            ),
        ),
    ],
)
def test_log_item_limits(capturing_server, response_code, item, make_client):
    client = make_client()
    capturing_server.respond_with(
        code=response_code,
        headers={
            "X-Sentry-Rate-Limits": "4711:log_item:organization:quota_exceeded:custom"
        },
    )

    envelope = Envelope()
    envelope.add_item(item)
    client.transport.capture_envelope(envelope)
    client.flush()

    assert len(capturing_server.captured) == 1
    assert capturing_server.captured[0].path == "/api/132/envelope/"
    capturing_server.clear_captured()

    assert set(client.transport._disabled_until) == {"log_item"}

    client.transport.capture_envelope(envelope)
    client.flush()

    assert len(capturing_server.captured) == 1

    envelope = capturing_server.captured[0].envelope
    assert envelope.items[0].type == "client_report"
    report = parse_json(envelope.items[0].get_bytes())

    assert {
        "category": "log_item",
        "reason": "ratelimit_backoff",
        "quantity": item.headers.get("item_count", 1),
    } in report["discarded_events"]

    expected_lost_bytes = 1243
    if item.payload.bytes == b"{}":
        expected_lost_bytes = 2

    assert {
        "category": "log_byte",
        "reason": "ratelimit_backoff",
        "quantity": expected_lost_bytes,
    } in report["discarded_events"]


@pytest.mark.parametrize("quantity", (1, 2, 10))
def test_record_lost_event_quantity(capturing_server, make_client, quantity):
    client = make_client()
    transport = client.transport

    transport.record_lost_event(reason="test", data_category="span", quantity=quantity)
    client.flush()

    (captured,) = capturing_server.captured  # Should only be one envelope
    envelope = captured.envelope
    (item,) = envelope.items  # Envelope should only have one item

    assert item.type == "client_report"

    report = parse_json(item.get_bytes())

    assert report["discarded_events"] == [
        {"category": "span", "reason": "test", "quantity": quantity}
    ]


@pytest.mark.parametrize(
    "item_type,content_type,data_category,byte_category",
    [
        (
            "span",
            "application/vnd.sentry.items.span.v2+json",
            "span",
            None,
        ),
        (
            "log",
            "application/vnd.sentry.items.log+json",
            "log_item",
            "log_byte",
        ),
        (
            "trace_metric",
            "application/vnd.sentry.items.trace-metric+json",
            "trace_metric",
            "trace_metric_byte",
        ),
    ],
)
@pytest.mark.parametrize("item_count", (1, 2, 10))
def test_record_lost_event_batched_item(
    capturing_server,
    make_client,
    item_type,
    content_type,
    data_category,
    byte_category,
    item_count,
):
    client = make_client()
    transport = client.transport

    batched_item = Item(
        type=item_type,
        content_type=content_type,
        headers={"item_count": item_count},
        payload=PayloadRef(
            json={"version": 2, "items": [{"index": i} for i in range(item_count)]}
        ),
    )

    transport.record_lost_event(reason="test", item=batched_item)
    client.flush()

    (captured,) = capturing_server.captured  # Should only be one envelope
    envelope = captured.envelope
    (item,) = envelope.items  # Envelope should only have one item

    assert item.type == "client_report"

    report = parse_json(item.get_bytes())
    discarded_events = report["discarded_events"]

    assert {
        "category": data_category,
        "reason": "test",
        "quantity": item_count,
    } in discarded_events

    if byte_category is None:
        assert len(discarded_events) == 1
    else:
        assert len(discarded_events) == 2
        assert {
            "category": byte_category,
            "reason": "test",
            "quantity": len(batched_item.get_bytes()),
        } in discarded_events


def test_failed_batched_items_record_item_count(capturing_server, make_client):
    client = make_client()
    capturing_server.respond_with(code=500)

    envelope = Envelope()
    for item_type, content_type in (
        ("span", "application/vnd.sentry.items.span.v2+json"),
        ("log", "application/vnd.sentry.items.log+json"),
        ("trace_metric", "application/vnd.sentry.items.trace-metric+json"),
    ):
        envelope.add_item(
            Item(
                type=item_type,
                content_type=content_type,
                headers={"item_count": 5},
                payload=PayloadRef(
                    json={"version": 2, "items": [{"index": i} for i in range(5)]}
                ),
            )
        )

    client.transport.capture_envelope(envelope)
    client.flush()

    assert len(capturing_server.captured) == 2
    client_report_envelope = capturing_server.captured[1].envelope
    (client_report,) = client_report_envelope.items
    assert client_report.type == "client_report"

    discarded_events = {
        (event["category"], event["reason"]): event["quantity"]
        for event in parse_json(client_report.get_bytes())["discarded_events"]
    }

    assert discarded_events[("span", "network_error")] == 5
    assert discarded_events[("log_item", "network_error")] == 5
    assert discarded_events[("trace_metric", "network_error")] == 5
    assert discarded_events[("log_byte", "network_error")] > 0
    assert discarded_events[("trace_metric_byte", "network_error")] > 0


@skip_under_gevent
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "debug,client_flush_method,use_pickle,compression_level,compression_algo",
    [
        # debug and client_flush_method alternate every case; use_pickle
        # alternates every two cases. This rotates those dimensions through the
        # fully-crossed (compression_level x compression_algo) grid so each
        # value is exercised without running the full cross product.
        (True, "close", True, None, "gzip"),
        (False, "flush", True, None, "br"),
        (True, "close", False, None, "zstd"),
        (True, "close", False, None, "<invalid>"),
        (False, "flush", False, None, None),
        (True, "close", True, 0, "gzip"),
        (False, "flush", True, 0, "br"),
        (True, "close", False, 0, "zstd"),
        (True, "close", False, 0, "<invalid>"),
        (False, "flush", False, 0, None),
        (True, "close", True, 9, "gzip"),
        (False, "flush", True, 9, "br"),
        (True, "close", False, 9, "zstd"),
        (True, "close", False, 9, "<invalid>"),
        (False, "flush", False, 9, None),
    ],
)
@pytest.mark.skipif(not PY38, reason="Async transport only supported in Python 3.8+")
async def test_transport_works_async(
    capturing_server,
    request,
    capsys,
    caplog,
    debug,
    make_client,
    client_flush_method,
    use_pickle,
    compression_level,
    compression_algo,
):
    caplog.set_level(logging.DEBUG)

    experiments = {}

    # Enable async transport
    experiments["transport_async"] = True

    client = make_client(
        debug=debug,
        transport_compression=compression_algo,
        transport_compression_level=compression_level,
        _experiments=experiments,
        integrations=[AsyncioIntegration()],
    )

    if use_pickle:
        client = pickle.loads(pickle.dumps(client))

    # Verify we're using async transport
    assert isinstance(client.transport, AsyncHttpTransport), (
        "Expected AsyncHttpTransport"
    )

    sentry_sdk.get_global_scope().set_client(client)
    request.addfinalizer(lambda: sentry_sdk.get_global_scope().set_client(None))

    add_breadcrumb(
        level="info", message="i like bread", timestamp=datetime.now(timezone.utc)
    )
    capture_message("löl")

    if client_flush_method == "close":
        await client.close_async(timeout=2.0)
    if client_flush_method == "flush":
        await client.flush_async(timeout=2.0)

    out, err = capsys.readouterr()
    assert not err and not out
    assert capturing_server.captured
    should_compress = (
        # default is to compress with zstd or brotli if available, gzip otherwise
        (compression_level is None)
        or (
            # setting compression level to 0 means don't compress
            compression_level > 0
        )
    ) and (
        # if we couldn't resolve to a known algo, we don't compress
        compression_algo != "<invalid>"
    )

    assert capturing_server.captured[0].compressed == should_compress
    # After flush, the worker task is still running, but the end of the test will shut down the event loop
    # Therefore, we need to explicitly close the client to clean up the worker task
    assert any("Sending envelope" in record.msg for record in caplog.records) == debug
    if client_flush_method == "flush":
        await client.close_async(timeout=2.0)


@skip_under_gevent
@pytest.mark.asyncio
@pytest.mark.skipif(not PY38, reason="Async transport requires Python 3.8+")
async def test_async_two_way_ssl_authentication():
    current_dir = os.path.dirname(__file__)
    cert_file = f"{current_dir}/test.pem"
    key_file = f"{current_dir}/test.key"

    client = Client(
        "https://foo@sentry.io/123",
        cert_file=cert_file,
        key_file=key_file,
        _experiments={"transport_async": True},
        integrations=[AsyncioIntegration()],
    )
    assert isinstance(client.transport, AsyncHttpTransport)

    options = client.transport._get_pool_options()
    assert options["ssl_context"] is not None

    await client.close_async()


@skip_under_gevent
@pytest.mark.asyncio
@pytest.mark.skipif(not PY38, reason="Async transport requires Python 3.8+")
async def test_async_transport_concurrent_requests(
    capturing_server, make_client, caplog
):
    """Test multiple simultaneous envelope submissions"""
    caplog.set_level(logging.DEBUG)
    client = make_client(
        _experiments={"transport_async": True}, integrations=[AsyncioIntegration()]
    )
    assert isinstance(client.transport, AsyncHttpTransport)
    sentry_sdk.get_global_scope().set_client(client)

    num_messages = 15

    async def send_message(i):
        capture_message(f"concurrent message {i}")

    tasks = [send_message(i) for i in range(num_messages)]
    await asyncio.gather(*tasks)
    await client.close_async(timeout=2.0)
    assert len(capturing_server.captured) == num_messages


@skip_under_gevent
@pytest.mark.asyncio
@pytest.mark.skipif(not PY38, reason="Async transport requires Python 3.8+")
async def test_async_transport_rate_limiting_with_concurrency(
    capturing_server, make_client, request
):
    """Test async transport rate limiting with concurrent requests"""
    client = make_client(
        _experiments={"transport_async": True}, integrations=[AsyncioIntegration()]
    )

    assert isinstance(client.transport, AsyncHttpTransport)
    sentry_sdk.get_global_scope().set_client(client)
    request.addfinalizer(lambda: sentry_sdk.get_global_scope().set_client(None))
    capturing_server.respond_with(
        code=429, headers={"X-Sentry-Rate-Limits": "60:error:organization"}
    )

    # Send one request first to trigger rate limiting
    capture_message("initial message")
    await asyncio.sleep(0.1)  # Wait for request to execute
    assert client.transport._check_disabled("error") is True
    capturing_server.clear_captured()

    async def send_message(i):
        capture_message(f"message {i}")
        await asyncio.sleep(0.01)

    await asyncio.gather(*[send_message(i) for i in range(5)])
    await asyncio.sleep(0.1)
    # New request should be dropped due to rate limiting
    assert len(capturing_server.captured) == 0
    await client.close_async(timeout=2.0)
