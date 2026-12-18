import uuid

import fakeredis
import pytest
from fakeredis import FakeRedis
from redis.exceptions import DataError
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.redis import RedisIntegration
from sentry_sdk.integrations.redis.utils import _get_safe_key, _key_as_string
from sentry_sdk.utils import parse_version

FAKEREDIS_VERSION = parse_version(fakeredis.__version__)


def test_no_cache_basic(sentry_init, capture_items):
    sentry_init(
        integrations=[
            RedisIntegration(),
        ],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.get("mycachekey")

    sentry_sdk.flush()

    assert len(items) == 2
    db_span, parent_span = items[0].payload, items[1].payload
    assert parent_span["name"] == "custom parent"
    assert db_span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY


def test_cache_basic(sentry_init, capture_items):
    sentry_init(
        integrations=[
            RedisIntegration(
                cache_prefixes=["mycache"],
            ),
        ],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.hget("mycachekey", "myfield")
        connection.get("mycachekey")
        connection.set("mycachekey1", "bla")
        connection.setex("mycachekey2", 10, "blub")
        connection.mget("mycachekey1", "mycachekey2")

    sentry_sdk.flush()

    # Close order: db spans close before their wrapping cache span,
    # and the "custom parent" segment closes last.
    assert len(items) == 10
    payloads = [item.payload for item in items]

    # hget: db only (HGET is not a cache command)
    assert payloads[0]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[0]["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "HGET"

    # get: db then cache.get
    assert payloads[1]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[1]["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "GET"
    assert payloads[2]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert payloads[2]["attributes"][ATTRIBUTE.DB_QUERY_TEXT] == "GET 'mycachekey'"

    # set: db then cache.put
    assert payloads[3]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[3]["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "SET"
    assert payloads[4]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.put"
    assert (
        payloads[4]["attributes"][ATTRIBUTE.DB_QUERY_TEXT] == "SET 'mycachekey1' 'bla'"
    )

    # setex: db then cache.put
    assert payloads[5]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[5]["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "SETEX"
    assert payloads[6]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.put"
    assert (
        payloads[6]["attributes"][ATTRIBUTE.DB_QUERY_TEXT]
        == "SETEX 'mycachekey2' 10 'blub'"
    )

    # mget: db then cache.get
    assert payloads[7]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[7]["attributes"][ATTRIBUTE.DB_OPERATION_NAME] == "MGET"
    assert payloads[8]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert (
        payloads[8]["attributes"][ATTRIBUTE.DB_QUERY_TEXT]
        == "MGET 'mycachekey1' 'mycachekey2'"
    )

    assert payloads[9]["name"] == "custom parent"


def test_cache_keys(sentry_init, capture_items):
    sentry_init(
        integrations=[
            RedisIntegration(
                cache_prefixes=["bla", "blub"],
            ),
        ],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.get("somethingelse")
        connection.get("blub")
        connection.get("blubkeything")
        connection.get("bl")

    sentry_sdk.flush()

    assert len(items) == 7
    payloads = [item.payload for item in items]

    # somethingelse: db only
    assert payloads[0]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[0]["name"] == "GET 'somethingelse'"

    # blub: db then cache.get
    assert payloads[1]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[1]["name"] == "GET 'blub'"
    assert payloads[2]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert payloads[2]["name"] == "blub"
    assert payloads[2]["attributes"][ATTRIBUTE.DB_QUERY_TEXT] == "GET 'blub'"

    # blubkeything: db then cache.get
    assert payloads[3]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[3]["name"] == "GET 'blubkeything'"
    assert payloads[4]["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert payloads[4]["name"] == "blubkeything"
    assert payloads[4]["attributes"][ATTRIBUTE.DB_QUERY_TEXT] == "GET 'blubkeything'"

    # bl: db only (no prefix match)
    assert payloads[5]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    assert payloads[5]["name"] == "GET 'bl'"

    assert payloads[6]["name"] == "custom parent"


def test_cache_data(sentry_init, capture_items):
    sentry_init(
        integrations=[
            RedisIntegration(
                cache_prefixes=["mycache"],
            ),
        ],
        traces_sample_rate=1.0,
    )

    # Use a unique host per parametrized run so fakeredis (which shares state
    # keyed by host:port) doesn't leak the SET from a prior run into this one.
    host = f"mycacheserver-{uuid.uuid4().hex}.io"
    connection = FakeRedis(host=host, port=6378)

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.get("mycachekey")
        connection.set("mycachekey", "事实胜于雄辩")
        connection.get("mycachekey")

    sentry_sdk.flush()

    # Close order: db then cache for each command, then parent
    assert len(items) == 7
    payloads = [item.payload for item in items]

    # First get (miss)
    assert payloads[0]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    cache_get_miss = payloads[1]
    assert cache_get_miss["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert cache_get_miss["name"] == "mycachekey"
    assert cache_get_miss["attributes"][ATTRIBUTE.CACHE_KEY] == ["mycachekey"]
    assert cache_get_miss["attributes"][ATTRIBUTE.CACHE_HIT] is False
    assert ATTRIBUTE.CACHE_ITEM_SIZE not in cache_get_miss["attributes"]
    if FAKEREDIS_VERSION <= (2, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_PORT not in cache_get_miss["attributes"]
    else:
        assert cache_get_miss["attributes"][ATTRIBUTE.NETWORK_PEER_PORT] == 6378
    if FAKEREDIS_VERSION <= (1, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_ADDRESS not in cache_get_miss["attributes"]
    else:
        assert cache_get_miss["attributes"][ATTRIBUTE.NETWORK_PEER_ADDRESS] == host

    # Set
    assert payloads[2]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    cache_put = payloads[3]
    assert cache_put["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.put"
    assert cache_put["name"] == "mycachekey"
    assert cache_put["attributes"][ATTRIBUTE.CACHE_KEY] == ["mycachekey"]
    assert ATTRIBUTE.CACHE_HIT not in cache_put["attributes"]
    assert cache_put["attributes"][ATTRIBUTE.CACHE_ITEM_SIZE] == 18
    if FAKEREDIS_VERSION <= (2, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_PORT not in cache_put["attributes"]
    else:
        assert cache_put["attributes"][ATTRIBUTE.NETWORK_PEER_PORT] == 6378
    if FAKEREDIS_VERSION <= (1, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_ADDRESS not in cache_put["attributes"]
    else:
        assert cache_put["attributes"][ATTRIBUTE.NETWORK_PEER_ADDRESS] == host

    # Second get (hit)
    assert payloads[4]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.DB_QUERY
    cache_get_hit = payloads[5]
    assert cache_get_hit["attributes"][ATTRIBUTE.SENTRY_OP] == "cache.get"
    assert cache_get_hit["attributes"][ATTRIBUTE.CACHE_KEY] == ["mycachekey"]
    assert cache_get_hit["attributes"][ATTRIBUTE.CACHE_HIT] is True
    assert cache_get_hit["attributes"][ATTRIBUTE.CACHE_ITEM_SIZE] == 18
    if FAKEREDIS_VERSION <= (2, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_PORT not in cache_get_hit["attributes"]
    else:
        assert cache_get_hit["attributes"][ATTRIBUTE.NETWORK_PEER_PORT] == 6378
    if FAKEREDIS_VERSION <= (1, 7, 1):
        assert ATTRIBUTE.NETWORK_PEER_ADDRESS not in cache_get_hit["attributes"]
    else:
        assert cache_get_hit["attributes"][ATTRIBUTE.NETWORK_PEER_ADDRESS] == host

    assert payloads[6]["name"] == "custom parent"


def test_cache_prefixes(sentry_init, capture_items):
    sentry_init(
        integrations=[
            RedisIntegration(
                cache_prefixes=["yes"],
            ),
        ],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.mget("yes", "no")
        connection.mget("no", 1, "yes")
        connection.mget("no", "yes.1", "yes.2")
        connection.mget("no.1", "no.2", "no.3")
        connection.mget("no.1", "no.2", "no.actually.yes")
        connection.mget(b"no.3", b"yes.5")
        connection.mget(uuid.uuid4().bytes)
        connection.mget(uuid.uuid4().bytes, "yes")

    sentry_sdk.flush()

    # 8 db spans + 5 cache spans + 1 parent
    assert len(items) == 14
    payloads = [item.payload for item in items]
    assert payloads[-1]["name"] == "custom parent"

    cache_spans = [
        p for p in payloads if p["attributes"].get(ATTRIBUTE.SENTRY_OP) == "cache.get"
    ]
    assert len(cache_spans) == 5

    assert cache_spans[0]["name"] == "yes, no"
    assert cache_spans[1]["name"] == "no, 1, yes"
    assert cache_spans[2]["name"] == "no, yes.1, yes.2"
    assert cache_spans[3]["name"] == "no.3, yes.5"
    assert cache_spans[4]["name"] == ", yes"


@pytest.mark.parametrize(
    "method_name,args,kwargs,expected_key",
    [
        (None, None, None, None),
        ("", None, None, None),
        ("set", ["bla", "valuebla"], None, ("bla",)),
        ("setex", ["bla", 10, "valuebla"], None, ("bla",)),
        ("get", ["bla"], None, ("bla",)),
        ("mget", ["bla", "blub", "foo"], None, ("bla", "blub", "foo")),
        ("set", [b"bla", "valuebla"], None, (b"bla",)),
        ("setex", [b"bla", 10, "valuebla"], None, (b"bla",)),
        ("get", [b"bla"], None, (b"bla",)),
        ("mget", [b"bla", "blub", "foo"], None, (b"bla", "blub", "foo")),
        ("not-important", None, {"something": "bla"}, None),
        ("not-important", None, {"key": None}, None),
        ("not-important", None, {"key": "bla"}, ("bla",)),
        ("not-important", None, {"key": b"bla"}, (b"bla",)),
        ("not-important", None, {"key": []}, None),
        (
            "not-important",
            None,
            {
                "key": [
                    "bla",
                ]
            },
            ("bla",),
        ),
        (
            "not-important",
            None,
            {"key": [b"bla", "blub", "foo"]},
            (b"bla", "blub", "foo"),
        ),
        (
            "not-important",
            None,
            {"key": b"\x00c\x0f\xeaC\xe1L\x1c\xbff\xcb\xcc\xc1\xed\xc6\t"},
            (b"\x00c\x0f\xeaC\xe1L\x1c\xbff\xcb\xcc\xc1\xed\xc6\t",),
        ),
        (
            "get",
            [b"\x00c\x0f\xeaC\xe1L\x1c\xbff\xcb\xcc\xc1\xed\xc6\t"],
            None,
            (b"\x00c\x0f\xeaC\xe1L\x1c\xbff\xcb\xcc\xc1\xed\xc6\t",),
        ),
        (
            "get",
            [123],
            None,
            (123,),
        ),
    ],
)
def test_get_safe_key(method_name, args, kwargs, expected_key):
    assert _get_safe_key(method_name, args, kwargs) == expected_key


@pytest.mark.parametrize(
    "key,expected_key",
    [
        (None, ""),
        (("bla",), "bla"),
        (("bla", "blub", "foo"), "bla, blub, foo"),
        ((b"bla",), "bla"),
        ((b"bla", "blub", "foo"), "bla, blub, foo"),
        (
            [
                "bla",
            ],
            "bla",
        ),
        (["bla", "blub", "foo"], "bla, blub, foo"),
        ([uuid.uuid4().bytes], ""),
        ({"key1": 1, "key2": 2}, "key1, key2"),
        (1, "1"),
        ([1, 2, 3, b"hello"], "1, 2, 3, hello"),
    ],
)
def test_key_as_string(key, expected_key):
    assert _key_as_string(key) == expected_key


@pytest.mark.parametrize(
    "ignore_rule",
    [
        {"attributes": {ATTRIBUTE.NETWORK_PEER_PORT: 63791}},
        {"attributes": {ATTRIBUTE.CACHE_KEY: ["mycachekey"]}},
    ],
)
def test_ignore_spans_cache_attributes(sentry_init, capture_items, ignore_rule):
    sentry_init(
        integrations=[RedisIntegration(cache_prefixes=["mycache"])],
        traces_sample_rate=1.0,
        ignore_spans=[ignore_rule],
    )

    connection = FakeRedis()
    connection.connection_pool.connection_kwargs.update(
        {"host": "localhost", "port": 63791}
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        connection.get("mycachekey")

    sentry_sdk.flush()

    ops = [item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) for item in items]
    assert OP.CACHE_GET not in ops
    assert OP.DB_QUERY in ops


@pytest.mark.parametrize(
    "value, expected_size",
    [
        (42, 2),
        (1.5, 3),
        (bytearray(b"abc"), 3),
        (memoryview(b"abcd"), 4),
    ],
)
def test_cache_set_non_string_value(sentry_init, capture_items, value, expected_size):
    sentry_init(
        integrations=[RedisIntegration(cache_prefixes=["mycache"])],
        traces_sample_rate=1.0,
    )

    connection = FakeRedis()

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        try:
            connection.set("mycachekey", value)
        except DataError:
            pytest.skip("value type not supported by this redis-py version")

    sentry_sdk.flush()

    (cache_put_span,) = [
        item.payload
        for item in items
        if item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.CACHE_PUT
    ]
    attributes = cache_put_span["attributes"]
    assert attributes[ATTRIBUTE.CACHE_KEY] == ["mycachekey"]
    assert attributes[ATTRIBUTE.CACHE_ITEM_SIZE] == expected_size
    assert ATTRIBUTE.NETWORK_PEER_ADDRESS in attributes


def test_cache_set_invalid_value_not_stringified(sentry_init):
    sentry_init(
        integrations=[RedisIntegration(cache_prefixes=["mycache"])],
        traces_sample_rate=1.0,
    )

    class Value:
        stringified = False

        def __str__(self):
            Value.stringified = True
            return "value"

    connection = FakeRedis()

    with sentry_sdk.start_span(name="custom parent"):
        with pytest.raises(DataError):
            connection.set("mycachekey", Value())

    assert not Value.stringified
