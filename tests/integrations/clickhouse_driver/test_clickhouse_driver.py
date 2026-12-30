"""
Tests need a local clickhouse instance running, this can best be done using
```sh
docker run -d -p 18123:8123 -p9000:9000 --name clickhouse-test --ulimit nofile=262144:262144 --rm clickhouse/clickhouse-server
```
"""

from typing import Any

import clickhouse_driver
from clickhouse_driver import Client, connect
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.integrations.clickhouse_driver import ClickhouseDriverIntegration
from tests.conftest import ApproxDict

EXPECT_PARAMS_IN_SELECT = True
if clickhouse_driver.VERSION < (0, 2, 6):
    EXPECT_PARAMS_IN_SELECT = False


def test_clickhouse_client_breadcrumbs(sentry_init, capture_events) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
    )
    events = capture_events()

    client = Client("localhost")
    client.execute("DROP TABLE IF EXISTS test")
    client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    client.execute("INSERT INTO test (x) VALUES", [{"x": 100}])
    client.execute("INSERT INTO test (x) VALUES", [[170], [200]])

    res = client.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150})
    assert res[0][0] == 370
    client.disconnect()

    capture_message("hi")

    (event,) = events

    expected_breadcrumbs: "list[dict[str, Any]]" = [
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "DROP TABLE IF EXISTS test",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "SELECT sum(x) FROM test WHERE x > 150",
            "type": "default",
        },
    ]

    for crumb in expected_breadcrumbs:
        crumb["data"] = ApproxDict(crumb["data"])

    for crumb in event["breadcrumbs"]["values"]:
        crumb.pop("timestamp", None)

    actual_query_breadcrumbs = [
        breadcrumb
        for breadcrumb in event["breadcrumbs"]["values"]
        if breadcrumb["category"] == "query"
    ]

    assert actual_query_breadcrumbs == expected_breadcrumbs


def test_clickhouse_client_breadcrumbs_with_data_collection(
    sentry_init, capture_events
) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        data_collection={"database_query_data": True},
    )
    events = capture_events()

    client = Client("localhost")
    client.execute("DROP TABLE IF EXISTS test")
    client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    client.execute("INSERT INTO test (x) VALUES", [{"x": 100}])
    client.execute("INSERT INTO test (x) VALUES", [[170], [200]])

    res = client.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150})
    assert res[0][0] == 370
    client.disconnect()

    capture_message("hi")

    (event,) = events

    expected_breadcrumbs: "list[dict[str, Any]]" = [
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
                "db.result": [],
            },
            "message": "DROP TABLE IF EXISTS test",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
                "db.result": [],
            },
            "message": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
                "db.result": [[370]],
            },
            "message": "SELECT sum(x) FROM test WHERE x > 150",
            "type": "default",
        },
    ]

    for crumb in expected_breadcrumbs:
        crumb["data"] = ApproxDict(crumb["data"])

    for crumb in event["breadcrumbs"]["values"]:
        crumb.pop("timestamp", None)

    assert event["breadcrumbs"]["values"] == expected_breadcrumbs


def test_clickhouse_client_breadcrumbs_with_data_collection_disabled(
    sentry_init, capture_events
) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        data_collection={"database_query_data": False},
    )
    events = capture_events()

    client = Client("localhost")
    client.execute("DROP TABLE IF EXISTS test")
    client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    client.execute("INSERT INTO test (x) VALUES", [{"x": 100}])
    client.execute("INSERT INTO test (x) VALUES", [[170], [200]])

    res = client.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150})
    assert res[0][0] == 370
    client.disconnect()

    capture_message("hi")

    (event,) = events

    expected_breadcrumbs: "list[dict[str, Any]]" = [
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "DROP TABLE IF EXISTS test",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "SELECT sum(x) FROM test WHERE x > 150",
            "type": "default",
        },
    ]

    for crumb in expected_breadcrumbs:
        crumb["data"] = ApproxDict(crumb["data"])

    for crumb in event["breadcrumbs"]["values"]:
        crumb.pop("timestamp", None)

    assert event["breadcrumbs"]["values"] == expected_breadcrumbs


def test_clickhouse_client(sentry_init, capture_items) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        traces_sample_rate=1.0,
        data_collection={"database_query_data": True},
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = Client("localhost")
        client.execute("DROP TABLE IF EXISTS test")
        client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
        client.execute("INSERT INTO test (x) VALUES", [{"x": 100}])
        client.execute("INSERT INTO test (x) VALUES", ((i,) for i in range(3)))

        res = client.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 2})
        assert res[0][0] == 100
        client.disconnect()

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert len(spans) > 1  # sanity check that db spans were actually streamed

    for span in spans:
        attribute_keys = {
            attribute["name"] if isinstance(attribute, dict) else attribute
            for attribute in span.get("attributes", {})
        }
        assert "db.result" not in attribute_keys


def test_clickhouse_client_send_data_generator(sentry_init, capture_events) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        data_collection={"database_query_data": True},
    )
    events = capture_events()

    client = Client("localhost")
    client.execute("DROP TABLE IF EXISTS test")
    client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    client.execute("INSERT INTO test (x) VALUES", ((i,) for i in range(3)))

    res = client.execute("SELECT sum(x) FROM test")
    assert res[0][0] == 3
    client.disconnect()

    capture_message("hi")

    (event,) = events

    (insert_breadcrumb,) = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb["message"] == "INSERT INTO test (x) VALUES"
    ]

    assert "db.params" not in insert_breadcrumb["data"]


def test_clickhouse_client_send_data_generator_with_data_collection_disabled(
    sentry_init, capture_events
) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        data_collection={"database_query_data": False},
    )
    events = capture_events()

    client = Client("localhost")
    client.execute("DROP TABLE IF EXISTS test")
    client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    client.execute("INSERT INTO test (x) VALUES", ((i,) for i in range(3)))

    res = client.execute("SELECT sum(x) FROM test")
    assert res[0][0] == 3
    client.disconnect()

    capture_message("hi")

    (event,) = events

    (insert_breadcrumb,) = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb["message"] == "INSERT INTO test (x) VALUES"
    ]

    assert "db.params" not in insert_breadcrumb["data"]


def test_clickhouse_client_spans(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    trace_id = None
    span_id = None

    with sentry_sdk.start_span(name="custom parent") as span:
        trace_id = span.trace_id
        span_id = span.span_id

        client = Client("localhost")
        client.execute("DROP TABLE IF EXISTS test")
        client.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
        client.execute("INSERT INTO test (x) VALUES", [{"x": 100}])
        client.execute("INSERT INTO test (x) VALUES", [[170], [200]])

        res = client.execute(
            "SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150}
        )
        assert res[0][0] == 370
        client.disconnect()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    expected_spans = [
        {
            "name": "DROP TABLE IF EXISTS test",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.DB_QUERY_TEXT: "DROP TABLE IF EXISTS test",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.DB_QUERY_TEXT: "CREATE TABLE test (x Int32) ENGINE = Memory",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "INSERT INTO test (x) VALUES",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.DB_QUERY_TEXT: "INSERT INTO test (x) VALUES",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "INSERT INTO test (x) VALUES",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.DB_QUERY_TEXT: "INSERT INTO test (x) VALUES",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "SELECT sum(x) FROM test WHERE x > 150",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.DB_QUERY_TEXT: "SELECT sum(x) FROM test WHERE x > 150",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "custom parent",
            "attributes": [],
            "trace_id": trace_id,
        },
    ]

    for span in expected_spans:
        span["attributes"] = ApproxDict(span["attributes"])

    for span in spans:
        span.pop("span_id", None)
        span.pop("start_timestamp", None)
        span.pop("end_timestamp", None)
        span.pop("is_segment", None)
        span.pop("status", None)

    assert spans == expected_spans


def test_clickhouse_dbapi_breadcrumbs(sentry_init, capture_events) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
    )
    events = capture_events()

    conn = connect("clickhouse://localhost")
    cursor = conn.cursor()
    cursor.execute("DROP TABLE IF EXISTS test")
    cursor.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
    cursor.executemany("INSERT INTO test (x) VALUES", [{"x": 100}])
    cursor.executemany("INSERT INTO test (x) VALUES", [[170], [200]])
    cursor.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150})
    res = cursor.fetchall()

    assert res[0][0] == 370
    conn.close()

    capture_message("hi")

    (event,) = events

    expected_breadcrumbs: "list[dict[str, Any]]" = [
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "DROP TABLE IF EXISTS test",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "INSERT INTO test (x) VALUES",
            "type": "default",
        },
        {
            "category": "query",
            "data": {
                "db.system": "clickhouse",
                "db.driver.name": "clickhouse-driver",
                "db.name": "",
                "db.user": "default",
                "server.address": "localhost",
                "server.port": 9000,
            },
            "message": "SELECT sum(x) FROM test WHERE x > 150",
            "type": "default",
        },
    ]

    for crumb in expected_breadcrumbs:
        crumb["data"] = ApproxDict(crumb["data"])

    for crumb in event["breadcrumbs"]["values"]:
        crumb.pop("timestamp", None)

    assert event["breadcrumbs"]["values"] == expected_breadcrumbs


def test_clickhouse_dbapi_spans(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    trace_id = None
    span_id = None

    with sentry_sdk.start_span(name="custom parent") as span:
        trace_id = span.trace_id
        span_id = span.span_id

        conn = connect("clickhouse://localhost")
        cursor = conn.cursor()
        cursor.execute("DROP TABLE IF EXISTS test")
        cursor.execute("CREATE TABLE test (x Int32) ENGINE = Memory")
        cursor.executemany("INSERT INTO test (x) VALUES", [{"x": 100}])
        cursor.executemany("INSERT INTO test (x) VALUES", [[170], [200]])
        cursor.execute("SELECT sum(x) FROM test WHERE x > %(minv)i", {"minv": 150})
        conn.close()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    expected_spans = [
        {
            "name": "DROP TABLE IF EXISTS test",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.DB_QUERY_TEXT: "DROP TABLE IF EXISTS test",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "CREATE TABLE test (x Int32) ENGINE = Memory",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.DB_QUERY_TEXT: "CREATE TABLE test (x Int32) ENGINE = Memory",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "INSERT INTO test (x) VALUES",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.DB_QUERY_TEXT: "INSERT INTO test (x) VALUES",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "INSERT INTO test (x) VALUES",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.DB_QUERY_TEXT: "INSERT INTO test (x) VALUES",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "SELECT sum(x) FROM test WHERE x > 150",
            "attributes": {
                ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
                ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
                ATTRIBUTE.DB_NAMESPACE: "",
                ATTRIBUTE.DB_USER: "default",
                ATTRIBUTE.DB_QUERY_TEXT: "SELECT sum(x) FROM test WHERE x > 150",
                ATTRIBUTE.SENTRY_OP: "db",
                ATTRIBUTE.SENTRY_ORIGIN: "auto.db.clickhouse_driver",
                ATTRIBUTE.SERVER_ADDRESS: "localhost",
                ATTRIBUTE.SERVER_PORT: 9000,
            },
            "trace_id": trace_id,
            "parent_span_id": span_id,
        },
        {
            "name": "custom parent",
            "attributes": [],
            "trace_id": trace_id,
        },
    ]

    for span in expected_spans:
        span["attributes"] = ApproxDict(span["attributes"])

    for span in spans:
        span.pop("span_id", None)
        span.pop("start_timestamp", None)
        span.pop("end_timestamp", None)
        span.pop("is_segment", None)
        span.pop("status", None)

    assert spans == expected_spans


def test_span_origin(sentry_init, capture_items):
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        conn = connect("clickhouse://localhost")
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        conn.close()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"
    assert (
        spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.clickhouse_driver"
    )


def test_ignore_spans_db_attributes(sentry_init, capture_items) -> None:
    sentry_init(
        integrations=[ClickhouseDriverIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[
            {"name": "SELECT 1", "attributes": {"db.system.name": "clickhouse"}},
        ],
    )
    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        client = Client("localhost")
        client.execute("SELECT 1")
        client.execute("SELECT 2")
        client.disconnect()

    sentry_sdk.flush()

    db_span_names = [
        item.payload["name"]
        for item in items
        if item.payload["attributes"].get("sentry.op") == "db"
    ]
    assert db_span_names == ["SELECT 2"]
