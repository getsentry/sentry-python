"""
Instrumentation for Redis

https://github.com/redis/redis-py
"""

from typing import TYPE_CHECKING

from sentry_sdk.integrations.redis._async_common import (
    patch_redis_async_client,
    patch_redis_async_pipeline,
)
from sentry_sdk.integrations.redis._sync_common import (
    patch_redis_client,
    patch_redis_pipeline,
)
from sentry_sdk.integrations.redis.modules.queries import _get_db_attributes

if TYPE_CHECKING:
    from typing import Any, Sequence


def _get_redis_command_args(command: "Any") -> "Sequence[Any]":
    return command[0]


def _patch_redis() -> None:
    from redis import Redis, client  # noqa: PLC0415

    patch_redis_client(
        Redis,
        is_cluster=False,
        get_db_attributes_fn=_get_db_attributes,
    )
    patch_redis_pipeline(
        client.Pipeline,
        is_cluster=False,
        get_command_args_fn=_get_redis_command_args,
        get_db_attributes_fn=_get_db_attributes,
    )

    # redis.asyncio was added in redis-py 4.2
    try:
        import redis.asyncio  # noqa: PLC0415
    except ImportError:
        pass
    else:
        patch_redis_async_client(
            redis.asyncio.client.Redis,
            is_cluster=False,
            get_db_attributes_fn=_get_db_attributes,
        )
        patch_redis_async_pipeline(
            redis.asyncio.client.Pipeline,
            False,
            _get_redis_command_args,
            get_db_attributes_fn=_get_db_attributes,
        )
