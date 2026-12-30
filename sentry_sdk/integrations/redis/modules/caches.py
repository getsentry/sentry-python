"""
Code used for the Caches module in Sentry
"""

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.consts import OP
from sentry_sdk.integrations.redis.utils import _get_safe_key, _key_as_string
from sentry_sdk.utils import capture_internal_exceptions, format_attribute

GET_COMMANDS = ("get", "mget")
SET_COMMANDS = ("set", "setex")

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Optional

    from sentry_sdk._types import Attributes
    from sentry_sdk.integrations.redis import RedisIntegration
    from sentry_sdk.traces import Span


def _get_op(name: str) -> "Optional[str]":
    op = None
    if name.lower() in GET_COMMANDS:
        op = OP.CACHE_GET
    elif name.lower() in SET_COMMANDS:
        op = OP.CACHE_PUT

    return op


def _compile_cache_span_properties(
    redis_command: str,
    args: "tuple[Any, ...]",
    kwargs: "dict[str, Any]",
    integration: "RedisIntegration",
) -> "dict[str, Any]":
    key = _get_safe_key(redis_command, args, kwargs)
    key_as_string = _key_as_string(key)
    keys_as_string = key_as_string.split(", ")

    is_cache_key = False
    for prefix in integration.cache_prefixes:
        for kee in keys_as_string:
            if kee.startswith(prefix):
                is_cache_key = True
                break
        if is_cache_key:
            break

    value = None
    if redis_command.lower() in SET_COMMANDS:
        value = args[-1]

    properties = {
        "op": _get_op(redis_command),
        "description": _get_cache_span_description(
            redis_command, args, kwargs, integration
        ),
        "key": key,
        "key_as_string": key_as_string,
        "redis_command": redis_command.lower(),
        "is_cache_key": is_cache_key,
        "value": value,
    }

    return properties


def _get_cache_span_description(
    redis_command: str,
    args: "tuple[Any, ...]",
    kwargs: "dict[str, Any]",
    integration: "RedisIntegration",
) -> str:
    description = _key_as_string(_get_safe_key(redis_command, args, kwargs))
    return description


def _get_cache_attributes(
    redis_client: "Any",
    properties: "dict[str, Any]",
) -> "Attributes":
    """Cache span attributes that are known before the command runs."""
    attributes: "Attributes" = {
        # ignore_spans sees the raw start_span attributes, so turn the key
        # tuple into the list it would be stored as
        ATTRIBUTE.CACHE_KEY: format_attribute(properties["key"]),
    }

    if properties["redis_command"] in SET_COMMANDS:
        value = properties["value"]
        # Only size types redis-py accepts, so we never run a user's __str__
        if isinstance(value, (bytes, bytearray, memoryview)):
            attributes[ATTRIBUTE.CACHE_ITEM_SIZE] = len(value)
        elif isinstance(value, str):
            attributes[ATTRIBUTE.CACHE_ITEM_SIZE] = len(value.encode("utf-8"))
        elif type(value) in (int, float):
            attributes[ATTRIBUTE.CACHE_ITEM_SIZE] = len(str(value))

    try:
        connection_params = redis_client.connection_pool.connection_kwargs
    except AttributeError:
        # If it is a cluster, there is no connection_pool attribute so we
        # need to get the default node from the cluster instance
        default_node = redis_client.get_default_node()
        connection_params = {
            "host": default_node.host,
            "port": default_node.port,
        }

    host = connection_params.get("host")
    if host is not None:
        attributes[ATTRIBUTE.NETWORK_PEER_ADDRESS] = host

    port = connection_params.get("port")
    if port is not None:
        attributes[ATTRIBUTE.NETWORK_PEER_PORT] = port

    return attributes


def _set_cache_data(
    span: "Span",
    properties: "dict[str, Any]",
    return_value: "Optional[Any]",
) -> None:
    """Set cache span attributes that depend on the command's result."""
    with capture_internal_exceptions():
        if properties["redis_command"] in GET_COMMANDS:
            if return_value is not None:
                span.set_attribute(ATTRIBUTE.CACHE_HIT, True)
                size = (
                    len(str(return_value).encode("utf-8"))
                    if not isinstance(return_value, bytes)
                    else len(return_value)
                )
                span.set_attribute(ATTRIBUTE.CACHE_ITEM_SIZE, size)
            else:
                span.set_attribute(ATTRIBUTE.CACHE_HIT, False)
