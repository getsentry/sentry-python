"""
Tests need a local Elasticsearch instance running, this can best be done using
```sh
docker run -d -p 9200:9200 --name elasticsearch-test --rm \
    -e discovery.type=single-node -e xpack.security.enabled=false \
    docker.elastic.co/elasticsearch/elasticsearch:9.1.4
```
"""

import json
import os
import uuid

import elasticsearch
import pytest
from elasticsearch import Elasticsearch, NotFoundError
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.integrations.elasticsearch import ElasticsearchIntegration
from tests.conftest import ApproxDict

ES_HOST = os.environ.get("SENTRY_PYTHON_TEST_ES_HOST", "localhost")
ES_URL = "http://{}:9200".format(ES_HOST)

# The client only passes `endpoint_id` and `path_parts` to `perform_request`
# since 8.12. On older versions spans are named after the HTTP request instead.
HAS_ENDPOINT_METADATA = elasticsearch.__version__ >= (8, 12, 0)


@pytest.fixture
def index():
    client = Elasticsearch(ES_URL)
    index = "sentry-test-{}".format(uuid.uuid4().hex[:8])
    client.indices.create(index=index)
    yield index
    client.options(ignore_status=404).indices.delete(index=index)


def test_breadcrumbs(sentry_init, capture_events, index) -> None:
    sentry_init(integrations=[ElasticsearchIntegration()])
    events = capture_events()

    client = Elasticsearch(ES_URL)
    client.index(index=index, id="1", document={"title": "hello"})
    client.indices.refresh(index=index)
    res = client.search(index=index, query={"match": {"title": "hello"}})
    assert res["hits"]["total"]["value"] == 1

    capture_message("hi")

    (event,) = events
    crumbs = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb["category"] == "query"
    ]

    if HAS_ENDPOINT_METADATA:
        assert [crumb["message"] for crumb in crumbs] == [
            "index",
            "indices.refresh",
            "search",
        ]
    else:
        assert [crumb["message"] for crumb in crumbs] == [
            "PUT /{}/_doc/1".format(index),
            "POST /{}/_refresh".format(index),
            "POST /{}/_search".format(index),
        ]
    for crumb in crumbs:
        assert crumb["data"] == ApproxDict(
            {
                ATTRIBUTE.DB_SYSTEM_NAME: "elasticsearch",
                ATTRIBUTE.SERVER_ADDRESS: ES_HOST,
                ATTRIBUTE.SERVER_PORT: 9200,
            }
        )

    if HAS_ENDPOINT_METADATA:
        assert crumbs[2]["data"][ATTRIBUTE.DB_OPERATION_NAME] == "search"
        assert crumbs[2]["data"][ATTRIBUTE.DB_COLLECTION_NAME] == index


def test_spans(sentry_init, capture_items, index) -> None:
    sentry_init(integrations=[ElasticsearchIntegration()], traces_sample_rate=1.0)
    items = capture_items("span")

    client = Elasticsearch(ES_URL)

    with sentry_sdk.start_span(name="test_segment") as segment:
        client.index(index=index, id="1", document={"title": "hello"})
        client.indices.refresh(index=index)
        client.search(index=index, query={"match": {"title": "hello"}})

    sentry_sdk.flush()

    spans = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) == "db"
    ]

    if HAS_ENDPOINT_METADATA:
        assert [span["name"] for span in spans] == [
            "index",
            "indices.refresh",
            "search",
        ]
    else:
        assert [span["name"] for span in spans] == [
            "PUT /{}/_doc/1".format(index),
            "POST /{}/_refresh".format(index),
            "POST /{}/_search".format(index),
        ]
    for span in spans:
        assert span["trace_id"] == segment.trace_id
        assert span["parent_span_id"] == segment.span_id
        assert span["status"] == "ok"
        assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.elasticsearch"
        assert span["attributes"][ATTRIBUTE.DB_SYSTEM_NAME] == "elasticsearch"
        assert span["attributes"][ATTRIBUTE.SERVER_ADDRESS] == ES_HOST
        assert span["attributes"][ATTRIBUTE.SERVER_PORT] == 9200

    search_span = spans[2]
    assert search_span["attributes"][ATTRIBUTE.URL_PATH] == "/{}/_search".format(index)
    assert search_span["attributes"][ATTRIBUTE.HTTP_REQUEST_METHOD] == "POST"
    if HAS_ENDPOINT_METADATA:
        assert search_span["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "search"
        assert search_span["attributes"][ATTRIBUTE.DB_COLLECTION_NAME] == index


@pytest.mark.parametrize(
    "data_collection,expect_query_body",
    [
        pytest.param({"database_query_data": True}, True, id="query_data_enabled"),
        pytest.param({"database_query_data": False}, False, id="query_data_disabled"),
        pytest.param({}, True, id="query_data_default"),
    ],
)
def test_query_body(
    sentry_init, capture_items, index, data_collection, expect_query_body
) -> None:
    sentry_init(
        integrations=[ElasticsearchIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )
    items = capture_items("span", "event")

    client = Elasticsearch(ES_URL)

    with sentry_sdk.start_span(name="test_segment"):
        client.search(index=index, query={"match": {"title": "hello"}})
        capture_message("hi")

    sentry_sdk.flush()

    (span,) = [
        item.payload
        for item in items
        if item.type == "span"
        and item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) == "db"
    ]
    (event,) = [item.payload for item in items if item.type == "event"]
    (crumb,) = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb["category"] == "query"
    ]

    if expect_query_body:
        expected = {"query": {"match": {"title": "hello"}}}
        assert json.loads(span["attributes"][ATTRIBUTE.DB_QUERY_TEXT]) == expected
        assert json.loads(crumb["data"][ATTRIBUTE.DB_QUERY_TEXT]) == expected
    else:
        assert ATTRIBUTE.DB_QUERY_TEXT not in span["attributes"]
        assert ATTRIBUTE.DB_QUERY_TEXT not in crumb["data"]


def test_errors_do_not_go_unnoticed(sentry_init, capture_items, index) -> None:
    sentry_init(integrations=[ElasticsearchIntegration()], traces_sample_rate=1.0)
    items = capture_items("span")

    client = Elasticsearch(ES_URL)

    with sentry_sdk.start_span(name="test_segment"):
        with pytest.raises(NotFoundError):
            client.get(index="does-not-exist-{}".format(index), id="1")

    sentry_sdk.flush()

    (span,) = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) == "db"
    ]

    if HAS_ENDPOINT_METADATA:
        assert span["name"] == "get"
    else:
        assert span["name"] == "GET /does-not-exist-{}/_doc/1".format(index)
    assert span["status"] == "error"


def test_client_untouched_when_integration_disabled(sentry_init, index) -> None:
    sentry_init(integrations=[], auto_enabling_integrations=False)

    client = Elasticsearch(ES_URL)
    client.index(index=index, id="1", document={"title": "hello"})
    client.indices.refresh(index=index)

    res = client.search(index=index, query={"match": {"title": "hello"}})
    assert res["hits"]["total"]["value"] == 1


@pytest.mark.asyncio
async def test_async_breadcrumbs(sentry_init, capture_events, index) -> None:
    AsyncElasticsearch = pytest.importorskip("elasticsearch").AsyncElasticsearch
    pytest.importorskip("aiohttp")

    sentry_init(integrations=[ElasticsearchIntegration()])
    events = capture_events()

    client = AsyncElasticsearch(ES_URL)
    try:
        await client.index(index=index, id="1", document={"title": "hello"})
        await client.indices.refresh(index=index)
        res = await client.search(index=index, query={"match": {"title": "hello"}})
        assert res["hits"]["total"]["value"] == 1
    finally:
        await client.close()

    capture_message("hi")

    (event,) = events
    crumbs = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb["category"] == "query"
    ]

    if HAS_ENDPOINT_METADATA:
        assert [crumb["message"] for crumb in crumbs] == [
            "index",
            "indices.refresh",
            "search",
        ]
    else:
        assert [crumb["message"] for crumb in crumbs] == [
            "PUT /{}/_doc/1".format(index),
            "POST /{}/_refresh".format(index),
            "POST /{}/_search".format(index),
        ]
    for crumb in crumbs:
        assert crumb["data"] == ApproxDict(
            {
                ATTRIBUTE.DB_SYSTEM_NAME: "elasticsearch",
                ATTRIBUTE.SERVER_ADDRESS: ES_HOST,
                ATTRIBUTE.SERVER_PORT: 9200,
            }
        )


@pytest.mark.asyncio
async def test_async_spans(sentry_init, capture_items, index) -> None:
    AsyncElasticsearch = pytest.importorskip("elasticsearch").AsyncElasticsearch
    pytest.importorskip("aiohttp")

    sentry_init(integrations=[ElasticsearchIntegration()], traces_sample_rate=1.0)
    items = capture_items("span")

    client = AsyncElasticsearch(ES_URL)
    try:
        with sentry_sdk.start_span(name="test_segment") as segment:
            await client.search(index=index, query={"match": {"title": "hello"}})
    finally:
        await client.close()

    sentry_sdk.flush()

    (span,) = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) == "db"
    ]

    if HAS_ENDPOINT_METADATA:
        assert span["name"] == "search"
        assert span["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "search"
    else:
        assert span["name"] == "POST /{}/_search".format(index)
    assert span["parent_span_id"] == segment.span_id
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.elasticsearch"
    assert span["attributes"][ATTRIBUTE.DB_SYSTEM_NAME] == "elasticsearch"
