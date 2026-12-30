import pytest
from fakeredis.aioredis import FakeRedis
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.consts import OP
from sentry_sdk.integrations.redis import RedisIntegration


@pytest.mark.asyncio
async def test_async_basic(sentry_init, capture_events):
    sentry_init(integrations=[RedisIntegration()])
    events = capture_events()

    connection = FakeRedis()

    await connection.get("foobar")
    await connection.connection_pool.disconnect()
    capture_message("hi")

    (event,) = events
    (crumb,) = event["breadcrumbs"]["values"]

    assert crumb == {
        "category": "redis",
        "message": "GET 'foobar'",
        "data": {
            "db.operation": "GET",
            "redis.key": "foobar",
            "redis.command": "GET",
            "redis.is_cluster": False,
        },
        "timestamp": crumb["timestamp"],
        "type": "redis",
    }


@pytest.mark.asyncio
async def test_async_redis_pipeline(sentry_init, capture_items):
    sentry_init(
        integrations=[RedisIntegration()],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        pipeline = connection.pipeline()
        pipeline.get("foo")
        pipeline.set("bar", 1)
        pipeline.set("baz", 2)
        await pipeline.execute()

    await connection.connection_pool.disconnect()
    sentry_sdk.flush()

    assert len(items) == 2
    pipeline_span, parent_span = items[0].payload, items[1].payload

    assert parent_span["name"] == "custom parent"
    assert pipeline_span["name"] == "redis.pipeline.execute"
    attrs = pipeline_span["attributes"]
    assert attrs[ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert attrs[ATTRIBUTE.DB_SYSTEM_NAME] == "redis"
    assert attrs[ATTRIBUTE.DB_DRIVER_NAME] == "redis-py"
    assert attrs[ATTRIBUTE.DB_NAMESPACE] == "0"
    assert attrs[ATTRIBUTE.SERVER_ADDRESS] == (
        connection.connection_pool.connection_kwargs.get("host")
    )
    assert attrs[ATTRIBUTE.SERVER_PORT] == 6379


@pytest.mark.asyncio
async def test_async_span_origin(sentry_init, capture_items):
    sentry_init(
        integrations=[RedisIntegration()],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")
    with sentry_sdk.start_span(name="custom parent"):
        # default case
        await connection.set("somekey", "somevalue")

        # pipeline
        pipeline = connection.pipeline(transaction=False)
        pipeline.get("somekey")
        pipeline.set("anotherkey", 1)
        await pipeline.execute()
    await connection.connection_pool.disconnect()
    sentry_sdk.flush()

    assert len(items) == 3
    set_span, pipeline_span, parent_span = [item.payload for item in items]

    assert parent_span["name"] == "custom parent"
    assert parent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"
    assert set_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.redis"
    assert pipeline_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.redis"


@pytest.mark.asyncio
async def test_async_ignore_spans_client_attributes(sentry_init, capture_items):
    sentry_init(
        integrations=[RedisIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[{"attributes": {ATTRIBUTE.DB_OPERATION_NAME: "SET"}}],
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        await connection.set("foo", "bar")
        await connection.get("foo")

    await connection.connection_pool.disconnect()
    sentry_sdk.flush()

    span_names = [item.payload["name"] for item in items]
    assert span_names == ["GET 'foo'", "custom parent"]


@pytest.mark.asyncio
async def test_async_ignore_spans_db_attributes(sentry_init, capture_items):
    sentry_init(
        integrations=[RedisIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[
            {
                "name": "redis.pipeline.execute",
                "attributes": {ATTRIBUTE.DB_SYSTEM_NAME: "redis"},
            },
        ],
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        pipeline = connection.pipeline()
        pipeline.get("foo")
        await pipeline.execute()

        await connection.get("foo")

    await connection.connection_pool.disconnect()
    sentry_sdk.flush()

    span_names = [item.payload["name"] for item in items]
    assert span_names == ["GET 'foo'", "custom parent"]
