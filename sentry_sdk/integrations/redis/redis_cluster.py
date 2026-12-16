"""
Instrumentation for RedisCluster
This is part of the main redis-py client.

https://github.com/redis/redis-py/blob/master/redis/cluster.py
"""

from typing import TYPE_CHECKING

from sentry_sdk.integrations.redis._sync_common import (
    patch_redis_client,
    patch_redis_pipeline,
)
from sentry_sdk.integrations.redis.modules.queries import (
    _get_db_attributes_from_connection_params,
)
from sentry_sdk.integrations.redis.utils import _parse_rediscluster_command

if TYPE_CHECKING:
    from typing import Any

    from redis import RedisCluster
    from redis.asyncio.cluster import (
        ClusterPipeline as AsyncClusterPipeline,
    )
    from redis.asyncio.cluster import (
        RedisCluster as AsyncRedisCluster,
    )

    from sentry_sdk._types import Attributes


def _get_async_cluster_db_attributes(
    async_redis_cluster_instance: "AsyncRedisCluster[Any]",
) -> "Attributes":
    default_node = async_redis_cluster_instance.get_default_node()
    if default_node is not None and default_node.connection_kwargs is not None:
        return _get_db_attributes_from_connection_params(default_node.connection_kwargs)

    return {}


def _get_async_cluster_pipeline_db_attributes(
    async_redis_cluster_pipeline_instance: "AsyncClusterPipeline[Any]",
) -> "Attributes":
    client = getattr(async_redis_cluster_pipeline_instance, "cluster_client", None)
    if client is None:
        # In older redis-py versions, the AsyncClusterPipeline had a `_client`
        # attr but it is private so potentially problematic and mypy does not
        # recognize it - see
        # https://github.com/redis/redis-py/blame/v5.0.0/redis/asyncio/cluster.py#L1386
        client = (
            async_redis_cluster_pipeline_instance._client  # type: ignore[attr-defined]
        )

    return _get_async_cluster_db_attributes(client)


def _get_cluster_db_attributes(
    redis_cluster_instance: "RedisCluster[Any]",
) -> "Attributes":
    default_node = redis_cluster_instance.get_default_node()

    if default_node is not None:
        connection_params = {
            "host": default_node.host,
            "port": default_node.port,
        }
        return _get_db_attributes_from_connection_params(connection_params)

    return {}


def _patch_redis_cluster() -> None:
    """Patches the cluster module on redis SDK (as opposed to rediscluster library)"""
    try:
        from redis import RedisCluster, cluster  # noqa: PLC0415
    except ImportError:
        pass
    else:
        patch_redis_client(
            RedisCluster,
            is_cluster=True,
            get_db_attributes_fn=_get_cluster_db_attributes,
        )
        patch_redis_pipeline(
            cluster.ClusterPipeline,
            is_cluster=True,
            get_command_args_fn=_parse_rediscluster_command,
            get_db_attributes_fn=_get_cluster_db_attributes,
        )

    try:
        from redis.asyncio import cluster as async_cluster  # noqa: PLC0415
    except ImportError:
        pass
    else:
        from sentry_sdk.integrations.redis._async_common import (  # noqa: PLC0415
            patch_redis_async_client,
            patch_redis_async_pipeline,
        )

        patch_redis_async_client(
            async_cluster.RedisCluster,
            is_cluster=True,
            get_db_attributes_fn=_get_async_cluster_db_attributes,
        )
        patch_redis_async_pipeline(
            async_cluster.ClusterPipeline,
            is_cluster=True,
            get_command_args_fn=_parse_rediscluster_command,
            get_db_attributes_fn=_get_async_cluster_pipeline_db_attributes,
        )
