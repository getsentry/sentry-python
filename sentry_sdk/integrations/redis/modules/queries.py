"""
Code used for the Queries module in Sentry
"""

from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.consts import OP
from sentry_sdk.integrations.redis.utils import _get_safe_command
from sentry_sdk.utils import capture_internal_exceptions

if TYPE_CHECKING:
    from typing import Any

    from redis import Redis

    from sentry_sdk._types import Attributes
    from sentry_sdk.integrations.redis import RedisIntegration


def _compile_db_span_properties(
    integration: "RedisIntegration", redis_command: str, args: "tuple[Any, ...]"
) -> "dict[str, Any]":
    description = _get_db_span_description(integration, redis_command, args)

    properties = {
        "op": OP.DB_QUERY,
        "description": description,
    }

    return properties


def _get_db_span_description(
    integration: "RedisIntegration", command_name: str, args: "tuple[Any, ...]"
) -> str:
    description = command_name

    with capture_internal_exceptions():
        description = _get_safe_command(command_name, args)

    return description


def _get_db_attributes_from_connection_params(
    connection_params: "dict[str, Any]",
) -> "Attributes":
    db = connection_params.get("db")
    host = connection_params.get("host")
    port = connection_params.get("port")

    attributes: "Attributes" = {
        ATTRIBUTE.DB_SYSTEM_NAME: "redis",
        ATTRIBUTE.DB_DRIVER_NAME: "redis-py",
    }

    if db is not None:
        attributes[ATTRIBUTE.DB_NAMESPACE] = str(db)

    if host is not None:
        attributes[ATTRIBUTE.SERVER_ADDRESS] = host

    if port is not None:
        attributes[ATTRIBUTE.SERVER_PORT] = port

    return attributes


def _get_db_attributes(redis_instance: "Redis[Any]") -> "Attributes":
    try:
        return _get_db_attributes_from_connection_params(
            redis_instance.connection_pool.connection_kwargs
        )
    except AttributeError:
        return {}  # connections_kwargs may be missing in some cases
