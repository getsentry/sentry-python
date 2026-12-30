import datetime
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from unittest import mock

import pytest
from pyreqwest.client import ClientBuilder, SyncClientBuilder
from pyreqwest.simple.request import pyreqwest_get as async_pyreqwest_get
from pyreqwest.simple.sync_request import pyreqwest_get as sync_pyreqwest_get
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.consts import MATCH_ALL, SPANDATA
from sentry_sdk.integrations.pyreqwest import PyreqwestIntegration
from tests.conftest import ApproxDict, get_free_port


class PyreqwestMockHandler(BaseHTTPRequestHandler):
    captured_requests: "list[Any]" = []

    def do_GET(self) -> None:
        self.captured_requests.append(
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )

        code = 200
        if "/status/" in self.path:
            try:
                code = int(self.path.split("/")[-1])
            except (ValueError, IndexError):
                code = 200

        self.send_response(code)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server_port():
    port = get_free_port()
    server = HTTPServer(("localhost", port), PyreqwestMockHandler)
    thread = Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    yield port
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def clear_captured_requests():
    PyreqwestMockHandler.captured_requests.clear()


def test_sync_client_spans(sentry_init, capture_items, server_port):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/hello?q=test#frag"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    assert len(spans) == 2
    span = spans[0]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == "http.client"
    assert span["name"] == f"GET http://localhost:{server_port}/hello"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.pyreqwest"

    assert (
        span["attributes"][ATTRIBUTE.URL_FULL]
        == f"http://localhost:{server_port}/hello?q=test#frag"
    )
    assert span["attributes"][ATTRIBUTE.URL_QUERY] == "q=test"
    assert span["attributes"][ATTRIBUTE.URL_FRAGMENT] == "frag"


@pytest.mark.asyncio
async def test_async_client_spans(sentry_init, capture_items, server_port):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    async with ClientBuilder().build() as client:
        with sentry_sdk.start_span(name="custom parent"):
            response = await client.get(url).build().send()
            assert response.status == 200

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    assert len(spans) == 2
    span = spans[0]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == "http.client"
    assert span["name"] == f"GET {url}"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.pyreqwest"

    assert span["attributes"][ATTRIBUTE.URL_FULL] == url


def test_sync_simple_request_spans(sentry_init, capture_items, server_port):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/hello-simple"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        response = sync_pyreqwest_get(url).send()
        assert response.status == 200

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    assert len(spans) == 2
    span = spans[0]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == "http.client"
    assert span["name"] == f"GET {url}"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.pyreqwest"
    assert span["attributes"][ATTRIBUTE.URL_FULL] == url


@pytest.mark.asyncio
async def test_async_simple_request_spans(sentry_init, capture_items, server_port):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/hello-simple-async"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        response = await async_pyreqwest_get(url).send()
        assert response.status == 200

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    assert len(spans) == 2
    span = spans[0]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == "http.client"
    assert span["name"] == f"GET {url}"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.pyreqwest"

    assert span["attributes"][ATTRIBUTE.URL_FULL] == url


def test_span_origin(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/origin"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.http.pyreqwest"


def test_outgoing_trace_headers(
    sentry_init,
    server_port,
    capture_items,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        trace_propagation_targets=["localhost"],
    )

    url = f"http://localhost:{server_port}/trace"
    items = capture_items("span")

    with sentry_sdk.start_span(
        name="custom parent",
    ):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

    assert len(PyreqwestMockHandler.captured_requests) == 1
    headers = PyreqwestMockHandler.captured_requests[0]["headers"]

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    http_span = next(
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == "http.client"
    )

    assert "sentry-trace" in headers
    assert headers["sentry-trace"].startswith(http_span["trace_id"])
    assert "baggage" in headers
    assert f"sentry-trace_id={http_span['trace_id']}" in headers["baggage"]


def test_outgoing_trace_headers_append_to_baggage(
    sentry_init,
    server_port,
    capture_items,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        trace_propagation_targets=["localhost"],
        release="d08ebdb9309e1b004c6f52202de58a09c2268e42",
    )

    url = f"http://localhost:{server_port}/baggage"
    items = capture_items("span")

    with mock.patch("sentry_sdk.tracing_utils.Random.randrange", return_value=500000):
        with sentry_sdk.start_span(
            name="/interactions/other-dogs/new-dog",
            attributes={
                ATTRIBUTE.SENTRY_OP: "greeting.sniff",
            },
        ):
            client = SyncClientBuilder().build()
            client.get(url).header("baggage", "custom=data").build().send()

    assert len(PyreqwestMockHandler.captured_requests) == 1
    headers = PyreqwestMockHandler.captured_requests[0]["headers"]

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    http_span = next(
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == "http.client"
    )

    assert "baggage" in headers
    baggage = headers["baggage"]
    assert "custom=data" in baggage
    assert f"sentry-trace_id={http_span['trace_id']}" in baggage
    assert "sentry-sample_rand=0.500000" in baggage
    assert "sentry-environment=production" in baggage
    assert "sentry-release=d08ebdb9309e1b004c6f52202de58a09c2268e42" in baggage
    assert "sentry-transaction=/interactions/other-dogs/new-dog" in baggage
    assert "sentry-sample_rate=1.0" in baggage
    assert "sentry-sampled=true" in baggage


@pytest.mark.parametrize(
    "trace_propagation_targets,trace_propagated",
    [
        [None, False],
        [[], False],
        [[MATCH_ALL], True],
        [["localhost"], True],
        [[r"https?:\/\/[\w\-]+(\.[\w\-]+)+\.net"], False],
    ],
)
def test_trace_propagation_targets(
    sentry_init,
    server_port,
    trace_propagation_targets,
    trace_propagated,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        trace_propagation_targets=trace_propagation_targets,
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/propagation"

    client = SyncClientBuilder().build()
    client.get(url).build().send()

    assert len(PyreqwestMockHandler.captured_requests) == 1
    headers = PyreqwestMockHandler.captured_requests[0]["headers"]

    if trace_propagated:
        assert "sentry-trace" in headers
    else:
        assert "sentry-trace" not in headers


@pytest.mark.tests_internal_exceptions
def test_omit_url_data_if_parsing_fails(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    url = f"http://localhost:{server_port}/parse-fail"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        with mock.patch(
            "sentry_sdk.integrations.pyreqwest.parse_url",
            side_effect=ValueError,
        ):
            client = SyncClientBuilder().build()
            client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]

    assert span["name"] == "GET [Filtered]"
    assert span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "GET"
    assert span["attributes"][ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE] == 200
    assert ATTRIBUTE.URL_FULL not in span["attributes"]
    assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    assert ATTRIBUTE.URL_FRAGMENT not in span["attributes"]


def test_request_source_disabled(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        enable_http_request_source=False,
        http_request_source_threshold_ms=0,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert ATTRIBUTE.CODE_LINE_NUMBER not in data
    assert ATTRIBUTE.CODE_NAMESPACE not in data
    assert ATTRIBUTE.CODE_FILE_PATH not in data
    assert ATTRIBUTE.CODE_FUNCTION not in data


@pytest.mark.parametrize("enable_http_request_source", [None, True])
def test_request_source_enabled(
    sentry_init,
    capture_items,
    server_port,
    enable_http_request_source,
):
    sentry_options = {
        "integrations": [PyreqwestIntegration()],
        "traces_sample_rate": 1.0,
        "http_request_source_threshold_ms": 0,
        "data_collection": {},
    }
    if enable_http_request_source is not None:
        sentry_options["enable_http_request_source"] = enable_http_request_source

    sentry_init(**sentry_options)

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert ATTRIBUTE.CODE_LINE_NUMBER in data
    assert ATTRIBUTE.CODE_NAMESPACE in data
    assert ATTRIBUTE.CODE_FILE_PATH in data
    assert ATTRIBUTE.CODE_FUNCTION in data


def test_request_source(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        enable_http_request_source=True,
        http_request_source_threshold_ms=0,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert type(data.get(ATTRIBUTE.CODE_LINE_NUMBER)) == int
    assert data.get(ATTRIBUTE.CODE_LINE_NUMBER) > 0
    assert (
        data.get(ATTRIBUTE.CODE_NAMESPACE)
        == "tests.integrations.pyreqwest.test_pyreqwest"
    )
    assert data.get(ATTRIBUTE.CODE_FILE_PATH).endswith(
        "tests/integrations/pyreqwest/test_pyreqwest.py"
    )

    is_relative_path = data.get(ATTRIBUTE.CODE_FILE_PATH)[0] != os.sep
    assert is_relative_path

    assert data.get(ATTRIBUTE.CODE_FUNCTION) == "test_request_source"


def test_request_source_with_module_in_search_path(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        enable_http_request_source=True,
        http_request_source_threshold_ms=0,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        from pyreqwest_helpers.helpers import get_request_with_client

        client = SyncClientBuilder().build()
        get_request_with_client(client, url)

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert type(data.get(ATTRIBUTE.CODE_LINE_NUMBER)) == int
    assert data.get(ATTRIBUTE.CODE_LINE_NUMBER) > 0
    assert data.get(ATTRIBUTE.CODE_NAMESPACE) == "pyreqwest_helpers.helpers"
    assert data.get(ATTRIBUTE.CODE_FILE_PATH) == "pyreqwest_helpers/helpers.py"

    is_relative_path = data.get(ATTRIBUTE.CODE_FILE_PATH)[0] != os.sep
    assert is_relative_path

    assert data.get(ATTRIBUTE.CODE_FUNCTION) == "get_request_with_client"


def test_no_request_source_if_duration_too_short(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        enable_http_request_source=True,
        http_request_source_threshold_ms=100,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        original_start_span = sentry_sdk.start_span

        @contextmanager
        def fake_start_span(*args, **kwargs):
            with original_start_span(*args, **kwargs) as span:
                span._start_timestamp = datetime.datetime(2024, 1, 1, microsecond=0)
                span._end_timestamp = datetime.datetime(2024, 1, 1, microsecond=99999)

                yield span

                span._end_timestamp = None

        with mock.patch(
            "sentry_sdk.integrations.pyreqwest.sentry_sdk.start_span",
            fake_start_span,
        ):
            client = SyncClientBuilder().build()
            client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert ATTRIBUTE.CODE_LINE_NUMBER not in data
    assert ATTRIBUTE.CODE_NAMESPACE not in data
    assert ATTRIBUTE.CODE_FILE_PATH not in data
    assert ATTRIBUTE.CODE_FUNCTION not in data


def test_request_source_if_duration_over_threshold(
    sentry_init,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        enable_http_request_source=True,
        http_request_source_threshold_ms=100,
    )

    url = f"http://localhost:{server_port}/hello"
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        original_start_span = sentry_sdk.start_span

        @contextmanager
        def fake_start_span(*args, **kwargs):
            with original_start_span(*args, **kwargs) as span:
                span._start_timestamp = datetime.datetime(2024, 1, 1, microsecond=0)
                span._end_timestamp = datetime.datetime(2024, 1, 1, microsecond=100001)

                yield span

                span._end_timestamp = None

        with mock.patch(
            "sentry_sdk.integrations.pyreqwest.sentry_sdk.start_span",
            fake_start_span,
        ):
            client = SyncClientBuilder().build()
            client.get(url).build().send()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = spans[0]
    data = span.get("attributes", {})

    assert ATTRIBUTE.CODE_LINE_NUMBER in data
    assert ATTRIBUTE.CODE_NAMESPACE in data
    assert ATTRIBUTE.CODE_FILE_PATH in data
    assert ATTRIBUTE.CODE_FUNCTION in data


def test_crumb_capture(
    sentry_init,
    capture_events,
    server_port,
):
    def before_breadcrumb(crumb, hint):
        crumb["data"]["extra"] = "foo"
        return crumb

    sentry_init(
        integrations=[PyreqwestIntegration()],
        before_breadcrumb=before_breadcrumb,
    )

    url = f"http://localhost:{server_port}/hello?q=test#frag"

    events = capture_events()

    client = SyncClientBuilder().build()
    response = client.get(url).build().send()
    assert response.status == 200

    capture_message("Testing!")

    (event,) = events

    crumb = event["breadcrumbs"]["values"][0]
    assert crumb["type"] == "http"
    assert crumb["category"] == "httplib"

    expected = {
        SPANDATA.HTTP_METHOD: "GET",
        SPANDATA.HTTP_STATUS_CODE: 200,
        "extra": "foo",
    }
    expected["url"] = f"http://localhost:{server_port}/hello?q=test#frag"
    expected[SPANDATA.HTTP_QUERY] = "q=test"
    expected[SPANDATA.HTTP_FRAGMENT] = "frag"

    assert crumb["data"] == ApproxDict(expected)


@pytest.mark.asyncio
async def test_async_crumb_capture(
    sentry_init,
    capture_events,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
    )

    url = f"http://localhost:{server_port}/hello?q=test#frag"

    events = capture_events()

    with sentry_sdk.start_span(name="segment"):
        async with ClientBuilder().build() as client:
            response = await client.get(url).build().send()
            assert response.status == 200

            capture_message("Testing!")

    (event,) = events

    crumb = event["breadcrumbs"]["values"][0]
    assert crumb["type"] == "http"
    assert crumb["category"] == "httplib"

    expected = {
        SPANDATA.HTTP_METHOD: "GET",
        SPANDATA.HTTP_STATUS_CODE: 200,
    }
    expected["url"] = f"http://localhost:{server_port}/hello?q=test#frag"
    expected[SPANDATA.HTTP_QUERY] = "q=test"
    expected[SPANDATA.HTTP_FRAGMENT] = "frag"

    assert crumb["data"] == ApproxDict(expected)


@pytest.mark.parametrize(
    "status_code,level",
    [
        (200, None),
        (301, None),
        (403, "warning"),
        (405, "warning"),
        (500, "error"),
    ],
)
def test_crumb_capture_client_error(
    sentry_init,
    capture_events,
    server_port,
    status_code,
    level,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
    )

    url = f"http://localhost:{server_port}/status/{status_code}"

    events = capture_events()

    with sentry_sdk.start_span(name="segment"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == status_code

        capture_message("Testing!")

    (event,) = events

    crumb = event["breadcrumbs"]["values"][0]
    assert crumb["type"] == "http"
    assert crumb["category"] == "httplib"

    if level is None:
        assert "level" not in crumb
    else:
        assert crumb["level"] == level

    assert crumb["data"] == ApproxDict(
        {
            SPANDATA.HTTP_METHOD: "GET",
            SPANDATA.HTTP_STATUS_CODE: status_code,
        }
    )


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
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
    ],
)
def test_url_query_data_collection_sync(
    sentry_init,
    capture_items,
    server_port,
    data_collection,
    expected_query,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    url = f"http://localhost:{server_port}/hello?toy=tennisball&color=red&auth=secret#frag"

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    if expected_query is None:
        assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    else:
        assert span["attributes"][ATTRIBUTE.URL_QUERY] == expected_query


@pytest.mark.asyncio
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
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            None,
            id="data_collection_off",
        ),
    ],
)
async def test_url_query_data_collection_async(
    sentry_init,
    capture_items,
    server_port,
    data_collection,
    expected_query,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    url = f"http://localhost:{server_port}/hello?toy=tennisball&color=red&auth=secret#frag"

    async with ClientBuilder().build() as client:
        with sentry_sdk.start_span(name="custom parent"):
            response = await client.get(url).build().send()
            assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    if expected_query is None:
        assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    else:
        assert span["attributes"][ATTRIBUTE.URL_QUERY] == expected_query


@pytest.mark.parametrize(
    "data_collection, expected_suffix",
    [
        pytest.param(
            {},
            "?toy=tennisball&color=red&auth=%5BFiltered%5D#frag",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "?toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D#frag",
            id="data_collection_allowlist",
        ),
    ],
)
def test_url_full_reassembly_sync(
    sentry_init,
    capture_items,
    server_port,
    data_collection,
    expected_suffix,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    assert span["attributes"][ATTRIBUTE.URL_FULL] == base_url + expected_suffix


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data_collection, expected_suffix",
    [
        pytest.param(
            {},
            "?toy=tennisball&color=red&auth=%5BFiltered%5D#frag",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "?toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D#frag",
            id="data_collection_allowlist",
        ),
    ],
)
async def test_url_full_reassembly_async(
    sentry_init,
    capture_items,
    server_port,
    data_collection,
    expected_suffix,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )

    items = capture_items("span")

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    async with ClientBuilder().build() as client:
        with sentry_sdk.start_span(name="custom parent"):
            response = await client.get(url).build().send()
            assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    assert span["attributes"][ATTRIBUTE.URL_FULL] == base_url + expected_suffix


def test_url_query_params_off_keeps_bare_url_sync(
    sentry_init, capture_items, server_port
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection={"url_query_params": {"mode": "off"}},
    )

    items = capture_items("span")

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    assert span["attributes"][ATTRIBUTE.URL_FULL] == base_url + "#frag"
    assert span["attributes"][ATTRIBUTE.URL_FRAGMENT] == "frag"


@pytest.mark.asyncio
async def test_url_query_params_off_keeps_bare_url_async(
    sentry_init, capture_items, server_port
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        data_collection={"url_query_params": {"mode": "off"}},
    )

    items = capture_items("span")

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    async with ClientBuilder().build() as client:
        with sentry_sdk.start_span(name="custom parent"):
            response = await client.get(url).build().send()
            assert response.status == 200

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    assert span["attributes"][ATTRIBUTE.URL_FULL] == base_url + "#frag"
    assert span["attributes"][ATTRIBUTE.URL_FRAGMENT] == "frag"


@pytest.mark.parametrize(
    "data_collection, expected_query",
    [
        pytest.param(
            {},
            "toy=tennisball&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D",
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            "",
            id="data_collection_off",
        ),
    ],
)
def test_crumb_url_query_data_collection_sync(
    sentry_init,
    capture_events,
    server_port,
    data_collection,
    expected_query,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        data_collection=data_collection,
    )

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    events = capture_events()

    with sentry_sdk.start_span(name="segment"):
        client = SyncClientBuilder().build()
        response = client.get(url).build().send()
        assert response.status == 200

        capture_message("Testing!")

    (event,) = events

    crumb = event["breadcrumbs"]["values"][0]

    expected_url = base_url
    if expected_query:
        expected_url += "?" + expected_query
    expected_url += "#frag"

    assert crumb["data"]["url"] == expected_url
    assert crumb["data"][SPANDATA.HTTP_QUERY] == expected_query
    assert crumb["data"][SPANDATA.HTTP_FRAGMENT] == "frag"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data_collection, expected_query",
    [
        pytest.param(
            {},
            "toy=tennisball&color=red&auth=%5BFiltered%5D",
            id="data_collection_denylist_default",
        ),
        pytest.param(
            {"url_query_params": {"mode": "allowlist", "terms": ["toy"]}},
            "toy=tennisball&color=%5BFiltered%5D&auth=%5BFiltered%5D",
            id="data_collection_allowlist",
        ),
        pytest.param(
            {"url_query_params": {"mode": "off"}},
            "",
            id="data_collection_off",
        ),
    ],
)
async def test_crumb_url_query_data_collection_async(
    sentry_init,
    capture_events,
    server_port,
    data_collection,
    expected_query,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        data_collection=data_collection,
    )

    base_url = f"http://localhost:{server_port}/hello"
    url = f"{base_url}?toy=tennisball&color=red&auth=secret#frag"

    events = capture_events()

    with sentry_sdk.start_span(name="segment"):
        async with ClientBuilder().build() as client:
            response = await client.get(url).build().send()
            assert response.status == 200

            capture_message("Testing!")

    (event,) = events

    crumb = event["breadcrumbs"]["values"][0]

    expected_url = base_url
    if expected_query:
        expected_url += "?" + expected_query
    expected_url += "#frag"

    assert crumb["data"]["url"] == expected_url
    assert crumb["data"][SPANDATA.HTTP_QUERY] == expected_query
    assert crumb["data"][SPANDATA.HTTP_FRAGMENT] == "frag"


@pytest.mark.tests_internal_exceptions
def test_omit_url_data_if_parsing_fails_data_collection(
    sentry_init,
    capture_events,
    capture_items,
    server_port,
):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    url = f"http://localhost:{server_port}/hello?toy=tennisball&color=red&auth=secret#frag"

    events = capture_events()

    with sentry_sdk.start_span(name="segment"):
        with mock.patch(
            "sentry_sdk.integrations.pyreqwest.parse_url",
            side_effect=ValueError,
        ):
            client = SyncClientBuilder().build()
            response = client.get(url).build().send()
            assert response.status == 200

        capture_message("Testing!")

    (event,) = events

    sentry_sdk.flush()

    span = [item.payload for item in items][0]

    assert ATTRIBUTE.URL_FULL not in span["attributes"]
    assert ATTRIBUTE.URL_QUERY not in span["attributes"]
    assert ATTRIBUTE.URL_FRAGMENT not in span["attributes"]

    crumb = event["breadcrumbs"]["values"][0]

    assert "url" not in crumb["data"]
    assert SPANDATA.HTTP_QUERY not in crumb["data"]
    assert SPANDATA.HTTP_FRAGMENT not in crumb["data"]


def test_ignore_spans_url_attributes(sentry_init, capture_items, server_port):
    sentry_init(
        integrations=[PyreqwestIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[
            {"attributes": {"url.full": f"http://localhost:{server_port}/health"}}
        ],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = SyncClientBuilder().build()
        client.get(f"http://localhost:{server_port}/health").build().send()
        client.get(f"http://localhost:{server_port}/hello").build().send()

    sentry_sdk.flush()

    http_spans = [
        item.payload
        for item in items
        if item.payload["attributes"].get("sentry.op") == "http.client"
    ]
    assert len(http_spans) == 1
    assert (
        http_spans[0]["attributes"]["url.full"]
        == f"http://localhost:{server_port}/hello"
    )
