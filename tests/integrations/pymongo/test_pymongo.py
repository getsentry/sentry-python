import pytest
from bson import Binary
from mockupdb import MockupDB, OpQuery
from pymongo import MongoClient
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import capture_message
from sentry_sdk.consts import SPANDATA
from sentry_sdk.integrations.pymongo import PyMongoIntegration, _strip_pii


@pytest.fixture(scope="session")
def mongo_server():
    server = MockupDB(verbose=True)
    server.autoresponds("ismaster", maxWireVersion=9)
    server.run()
    server.autoresponds({"find": "test_collection"}, cursor={"id": 0, "firstBatch": []})
    # Find query changed somewhere between PyMongo 3.1 and 3.12.
    # This line is to respond to "find" queries sent by old PyMongo the same way it's done above.
    server.autoresponds(OpQuery({"foobar": 1}), cursor={"id": 0, "firstBatch": []})
    server.autoresponds({"insert": "test_collection"}, ok=1)
    server.autoresponds({"insert": "erroneous"}, ok=0, errmsg="test error")
    yield server
    server.stop()


DATA_COLLECTION_DATABASE_QUERY_DATA_USE_CASES = [
    pytest.param(
        {"database_query_data": True},
        True,
        id="query_data_enabled",
    ),
    pytest.param(
        {"database_query_data": False},
        False,
        id="query_data_disabled",
    ),
    pytest.param(
        {},
        True,
        id="query_data_default",
    ),
]


@pytest.mark.parametrize(
    "data_collection,expect_query_values", DATA_COLLECTION_DATABASE_QUERY_DATA_USE_CASES
)
def test_segment(
    sentry_init, capture_items, mongo_server, data_collection, expect_query_values
):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )
    items = capture_items("span")

    with MongoClient(mongo_server.uri) as connection, sentry_sdk.start_span(
        name="test_segment"
    ):
        list(
            connection["test_db"]["test_collection"].find({"foobar": 1})
        )  # force query execution
        connection["test_db"]["test_collection"].insert_one({"foo": 2})
        try:
            connection["test_db"]["erroneous"].insert_many([{"bar": 3}, {"baz": 4}])
            pytest.fail("Request should raise")
        except Exception:
            pass

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert len(spans) == 4

    (find, insert_success, insert_fail, segment) = spans
    assert segment["name"] == "test_segment"

    for span in find, insert_success, insert_fail:
        attrs = span["attributes"]
        assert attrs[ATTRIBUTE.DB_SYSTEM_NAME] == "mongodb"
        assert attrs[ATTRIBUTE.DB_DRIVER_NAME] == "pymongo"
        assert attrs[ATTRIBUTE.DB_NAMESPACE] == "test_db"
        assert attrs[ATTRIBUTE.SERVER_ADDRESS] == "localhost"
        assert attrs[ATTRIBUTE.SERVER_PORT] == mongo_server.port
        assert attrs[ATTRIBUTE.SENTRY_OP] == "db"
        assert attrs[ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.pymongo"

    assert find["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "find"
    assert insert_success["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "insert"
    assert insert_fail["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "insert"

    assert find["name"].startswith('{"find')
    assert insert_success["name"].startswith('{"insert')
    assert insert_fail["name"].startswith('{"insert')

    assert find["attributes"][ATTRIBUTE.DB_COLLECTION_NAME] == "test_collection"
    assert (
        insert_success["attributes"][ATTRIBUTE.DB_COLLECTION_NAME] == "test_collection"
    )
    assert insert_fail["attributes"][ATTRIBUTE.DB_COLLECTION_NAME] == "erroneous"

    for span in find, insert_success, insert_fail:
        assert span["attributes"][ATTRIBUTE.DB_QUERY_TEXT] == span["name"]

    if expect_query_values:
        assert "1" in find["name"]
        assert "2" in insert_success["name"]
        assert "3" in insert_fail["name"] and "4" in insert_fail["name"]
    else:
        assert "1" not in find["name"]
        assert "2" not in insert_success["name"]
        assert "3" not in insert_fail["name"] and "4" not in insert_fail["name"]

    assert find["status"] == "ok"
    assert insert_success["status"] == "ok"
    assert insert_fail["status"] == "error"


@pytest.mark.parametrize(
    "data_collection,expect_query_values", DATA_COLLECTION_DATABASE_QUERY_DATA_USE_CASES
)
def test_breadcrumbs(
    sentry_init, capture_items, mongo_server, data_collection, expect_query_values
):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
        data_collection=data_collection,
    )
    items = capture_items("event")

    with MongoClient(mongo_server.uri) as connection:
        list(
            connection["test_db"]["test_collection"].find({"foobar": 1})
        )  # force query execution
    capture_message("hi")

    event = items[0].payload
    (crumb,) = event["breadcrumbs"]["values"]

    assert crumb["category"] == "query"
    assert crumb["message"].startswith('{"find')
    if expect_query_values:
        assert "1" in crumb["message"]
    else:
        assert "1" not in crumb["message"]
    assert crumb["type"] == "db"

    data = crumb["data"]
    assert data["db.namespace"] == "test_db"
    assert data["db.system.name"] == "mongodb"
    assert data["db.driver.name"] == "pymongo"
    assert data["db.operation.name"] == "find"
    assert data["db.collection.name"] == "test_collection"
    assert data["db.query.text"] == crumb["message"]
    assert data["sentry.op"] == "db"
    assert data["sentry.origin"] == "auto.db.pymongo"
    assert data[SPANDATA.SERVER_ADDRESS] == "localhost"
    assert data[SPANDATA.SERVER_PORT] == mongo_server.port


@pytest.mark.parametrize(
    "testcase",
    [
        {
            "command": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {
                        "username": "anton2",
                        "email": "anton@somewhere.io",
                        "password": "c4e86722fb56d946f7ddeecdae47e1c4458bf98a0a3ee5d5113111adf7bf0175",
                        "_id": "635bc7403cb4f8a736f61cf2",
                    }
                ],
            },
            "command_stripped": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {"username": "%s", "email": "%s", "password": "%s", "_id": "%s"}
                ],
            },
        },
        {
            "command": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {
                        "username": "indiana4",
                        "email": "indy@jones.org",
                        "password": "63e86722fb56d946f7ddeecdae47e1c4458bf98a0a3ee5d5113111adf7bf016b",
                        "_id": "635bc7403cb4f8a736f61cf3",
                    }
                ],
            },
            "command_stripped": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {"username": "%s", "email": "%s", "password": "%s", "_id": "%s"}
                ],
            },
        },
        {
            "command": {
                "find": "my_collection",
                "filter": {},
                "limit": 1,
                "singleBatch": True,
            },
            "command_stripped": {
                "find": "my_collection",
                "filter": {},
                "limit": 1,
                "singleBatch": True,
            },
        },
        {
            "command": {
                "find": "my_collection",
                "filter": {"username": "notthere"},
                "limit": 1,
                "singleBatch": True,
            },
            "command_stripped": {
                "find": "my_collection",
                "filter": {"username": "%s"},
                "limit": 1,
                "singleBatch": True,
            },
        },
        {
            "command": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {
                        "username": "userx1",
                        "email": "x@somewhere.io",
                        "password": "ccc86722fb56d946f7ddeecdae47e1c4458bf98a0a3ee5d5113111adf7bf0175",
                        "_id": "635bc7403cb4f8a736f61cf4",
                    },
                    {
                        "username": "userx2",
                        "email": "x@somewhere.io",
                        "password": "xxx86722fb56d946f7ddeecdae47e1c4458bf98a0a3ee5d5113111adf7bf0175",
                        "_id": "635bc7403cb4f8a736f61cf5",
                    },
                ],
            },
            "command_stripped": {
                "insert": "my_collection",
                "ordered": True,
                "documents": [
                    {"username": "%s", "email": "%s", "password": "%s", "_id": "%s"},
                    {"username": "%s", "email": "%s", "password": "%s", "_id": "%s"},
                ],
            },
        },
        {
            "command": {
                "find": "my_collection",
                "filter": {"email": "ada@lovelace.com"},
            },
            "command_stripped": {"find": "my_collection", "filter": {"email": "%s"}},
        },
        {
            "command": {
                "aggregate": "my_collection",
                "pipeline": [{"$match": {}}, {"$group": {"_id": 1, "n": {"$sum": 1}}}],
                "cursor": {},
            },
            "command_stripped": {
                "aggregate": "my_collection",
                "pipeline": [{"$match": {}}, {"$group": {"_id": 1, "n": {"$sum": 1}}}],
                "cursor": "%s",
            },
        },
        {
            "command": {
                "aggregate": "my_collection",
                "pipeline": [
                    {"$match": {"email": "x@somewhere.io"}},
                    {"$group": {"_id": 1, "n": {"$sum": 1}}},
                ],
                "cursor": {},
            },
            "command_stripped": {
                "aggregate": "my_collection",
                "pipeline": [
                    {"$match": {"email": "%s"}},
                    {"$group": {"_id": 1, "n": {"$sum": 1}}},
                ],
                "cursor": "%s",
            },
        },
        {
            "command": {
                "createIndexes": "my_collection",
                "indexes": [{"name": "username_1", "key": [("username", 1)]}],
            },
            "command_stripped": {
                "createIndexes": "my_collection",
                "indexes": [{"name": "username_1", "key": [("username", 1)]}],
            },
        },
        {
            "command": {
                "update": "my_collection",
                "ordered": True,
                "updates": [
                    ("q", {"email": "anton@somewhere.io"}),
                    (
                        "u",
                        {
                            "email": "anton2@somwehre.io",
                            "extra_field": "extra_content",
                            "new": "bla",
                        },
                    ),
                    ("multi", False),
                    ("upsert", False),
                ],
            },
            "command_stripped": {
                "update": "my_collection",
                "ordered": True,
                "updates": "%s",
            },
        },
        {
            "command": {
                "update": "my_collection",
                "ordered": True,
                "updates": [
                    ("q", {"email": "anton2@somwehre.io"}),
                    ("u", {"$rename": {"new": "new_field"}}),
                    ("multi", False),
                    ("upsert", False),
                ],
            },
            "command_stripped": {
                "update": "my_collection",
                "ordered": True,
                "updates": "%s",
            },
        },
        {
            "command": {
                "update": "my_collection",
                "ordered": True,
                "updates": [
                    ("q", {"email": "x@somewhere.io"}),
                    ("u", {"$rename": {"password": "pwd"}}),
                    ("multi", True),
                    ("upsert", False),
                ],
            },
            "command_stripped": {
                "update": "my_collection",
                "ordered": True,
                "updates": "%s",
            },
        },
        {
            "command": {
                "delete": "my_collection",
                "ordered": True,
                "deletes": [("q", {"username": "userx2"}), ("limit", 1)],
            },
            "command_stripped": {
                "delete": "my_collection",
                "ordered": True,
                "deletes": "%s",
            },
        },
        {
            "command": {
                "delete": "my_collection",
                "ordered": True,
                "deletes": [("q", {"email": "xplus@somewhere.io"}), ("limit", 0)],
            },
            "command_stripped": {
                "delete": "my_collection",
                "ordered": True,
                "deletes": "%s",
            },
        },
        {
            "command": {
                "findAndModify": "my_collection",
                "query": {"email": "ada@lovelace.com"},
                "new": False,
                "remove": True,
            },
            "command_stripped": {
                "findAndModify": "my_collection",
                "query": {"email": "%s"},
                "new": "%s",
                "remove": "%s",
            },
        },
        {
            "command": {
                "findAndModify": "my_collection",
                "query": {"email": "anton2@somewhere.io"},
                "new": False,
                "update": {"email": "anton3@somwehre.io", "extra_field": "xxx"},
                "upsert": False,
            },
            "command_stripped": {
                "findAndModify": "my_collection",
                "query": {"email": "%s"},
                "new": "%s",
                "update": {"email": "%s", "extra_field": "%s"},
                "upsert": "%s",
            },
        },
        {
            "command": {
                "findAndModify": "my_collection",
                "query": {"email": "anton3@somewhere.io"},
                "new": False,
                "update": {"$rename": {"extra_field": "extra_field2"}},
                "upsert": False,
            },
            "command_stripped": {
                "findAndModify": "my_collection",
                "query": {"email": "%s"},
                "new": "%s",
                "update": {"$rename": "%s"},
                "upsert": "%s",
            },
        },
        {
            "command": {
                "renameCollection": "test.my_collection",
                "to": "test.new_collection",
            },
            "command_stripped": {
                "renameCollection": "test.my_collection",
                "to": "test.new_collection",
            },
        },
        {
            "command": {"drop": "new_collection"},
            "command_stripped": {"drop": "new_collection"},
        },
    ],
)
def test_strip_pii(testcase):
    assert _strip_pii(testcase["command"]) == testcase["command_stripped"]


def test_span_origin(sentry_init, capture_items, mongo_server):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with MongoClient(mongo_server.uri) as connection, sentry_sdk.start_span(
        name="test_segment"
    ):
        list(
            connection["test_db"]["test_collection"].find({"foobar": 1})
        )  # force query execution
    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert len(spans) == 2
    (db_span, segment) = spans
    assert segment["name"] == "test_segment"
    assert db_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.db.pymongo"


def test_status_on_success(sentry_init, capture_items, mongo_server):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with MongoClient(mongo_server.uri) as connection, sentry_sdk.start_span(
        name="test_segment"
    ):
        connection["test_db"]["test_collection"].insert_one({"foo": 1})
    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert len(spans) == 2
    (db_span, segment) = spans
    assert segment["name"] == "test_segment"
    assert db_span["status"] == "ok"


def test_status_on_failure(sentry_init, capture_items, mongo_server):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with MongoClient(mongo_server.uri) as connection, sentry_sdk.start_span(
        name="test_segment"
    ):
        try:
            connection["test_db"]["erroneous"].insert_many([{"bar": 3}])
            pytest.fail("Request should raise")
        except Exception:
            pass
    sentry_sdk.flush()

    spans = [item.payload for item in items]

    assert len(spans) == 2
    (db_span, segment) = spans

    assert segment["name"] == "test_segment"
    assert db_span["status"] == "error"


def test_binary_in_query(sentry_init, capture_items, mongo_server):
    sentry_init(
        integrations=[PyMongoIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    with MongoClient(mongo_server.uri) as connection, sentry_sdk.start_span(
        name="test_segment"
    ):
        list(
            connection["test_db"]["test_collection"].find({"data": Binary(b"abc", 0)})
        )  # force query execution
    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert len(spans) == 2
    (db_span, segment) = spans
    assert segment["name"] == "test_segment"
    # bytes/Binary values are serialized with repr() instead of str(), which
    # avoids a BytesWarning under `python -b` (str() on a bytes instance) and
    # keeps the Binary subtype instead of the lossy "b'abc'" form.
    assert "Binary(b'abc', 0)" in db_span["name"]
