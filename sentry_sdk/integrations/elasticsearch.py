import functools
import json
from typing import TYPE_CHECKING, TypeVar

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.utils import capture_internal_exceptions

# Hack to get new Python features working in older versions
# without introducing a hard dependency on `typing_extensions`
# from: https://stackoverflow.com/a/71944042/300572
if TYPE_CHECKING:
    from typing import Any, Awaitable, Callable, ParamSpec

    from sentry_sdk._types import Attributes
else:
    # Fake ParamSpec
    class ParamSpec:
        def __init__(self, _):
            self.args = None
            self.kwargs = None

    # Callable[anything] will return None
    class _Callable:
        def __getitem__(self, _):
            return None

    # Make instances
    Callable = _Callable()

try:
    from elasticsearch import (  # type: ignore[import-not-found]
        __version__ as ES_VERSION,
    )
    from elasticsearch._sync.client._base import (  # type: ignore[import-not-found]
        BaseClient,
    )
except ImportError:
    raise DidNotEnable("elasticsearch not installed.")

try:
    from elasticsearch._async.client._base import (  # type: ignore[import-not-found]
        BaseClient as AsyncBaseClient,
    )
except ImportError:
    # The async client's transport has optional dependencies. Missing them
    # should not disable instrumentation of the sync client.
    AsyncBaseClient = None


P = ParamSpec("P")
T = TypeVar("T")


class ElasticsearchIntegration(Integration):
    identifier = "elasticsearch"
    origin = f"auto.db.{identifier}"

    @staticmethod
    def setup_once() -> None:
        _check_minimum_version(ElasticsearchIntegration, ES_VERSION)

        # Every API method of both the sync and the async client funnels its
        # HTTP call through its class's `perform_request`, so patching the two
        # of them covers the whole API surface, including raw
        # `client.perform_request()` calls.
        BaseClient.perform_request = _wrap_perform_request(BaseClient.perform_request)
        if AsyncBaseClient is not None:
            AsyncBaseClient.perform_request = _wrap_perform_request_async(
                AsyncBaseClient.perform_request
            )


def _wrap_perform_request(f: "Callable[P, T]") -> "Callable[P, T]":
    @functools.wraps(f)
    def _inner(*args: "P.args", **kwargs: "P.kwargs") -> "T":
        if sentry_sdk.get_client().get_integration(ElasticsearchIntegration) is None:
            return f(*args, **kwargs)

        name, attributes = _get_request_data(args, kwargs)

        with capture_internal_exceptions():
            sentry_sdk.add_breadcrumb(message=name, category="query", data=attributes)

        if sentry_sdk.get_current_span() is None:
            return f(*args, **kwargs)

        with sentry_sdk.start_span(
            name=name,
            attributes={
                **attributes,
                ATTRIBUTE.SENTRY_OP: OP.DB,
                ATTRIBUTE.SENTRY_ORIGIN: ElasticsearchIntegration.origin,
            },
        ):
            return f(*args, **kwargs)

    return _inner


def _wrap_perform_request_async(
    f: "Callable[P, Awaitable[T]]",
) -> "Callable[P, Awaitable[T]]":
    @functools.wraps(f)
    async def _inner(*args: "P.args", **kwargs: "P.kwargs") -> "T":
        if sentry_sdk.get_client().get_integration(ElasticsearchIntegration) is None:
            return await f(*args, **kwargs)

        name, attributes = _get_request_data(args, kwargs)

        with capture_internal_exceptions():
            sentry_sdk.add_breadcrumb(message=name, category="query", data=attributes)

        if sentry_sdk.get_current_span() is None:
            return await f(*args, **kwargs)

        with sentry_sdk.start_span(
            name=name,
            attributes={
                **attributes,
                ATTRIBUTE.SENTRY_OP: OP.DB,
                ATTRIBUTE.SENTRY_ORIGIN: ElasticsearchIntegration.origin,
            },
        ):
            return await f(*args, **kwargs)

    return _inner


def _get_request_data(args: "Any", kwargs: "Any") -> "tuple[str, Attributes]":
    instance = args[0]
    method = args[1] if len(args) > 1 else kwargs.get("method")
    path = args[2] if len(args) > 2 else kwargs.get("path")
    # `endpoint_id` (e.g. "search", "indices.refresh") and `path_parts` (e.g.
    # {"index": "my-index"}) are only passed by elasticsearch >= 8.12.
    endpoint_id = kwargs.get("endpoint_id")
    path_parts = kwargs.get("path_parts")

    name = str(endpoint_id) if endpoint_id else "{} {}".format(method, path)

    attributes: "Attributes" = {ATTRIBUTE.DB_SYSTEM_NAME: "elasticsearch"}

    if endpoint_id:
        attributes[ATTRIBUTE.DB_OPERATION_NAME] = str(endpoint_id)

    if method:
        attributes[ATTRIBUTE.HTTP_REQUEST_METHOD] = str(method)

    if path:
        attributes[ATTRIBUTE.URL_PATH] = str(path)

    if path_parts:
        with capture_internal_exceptions():
            index = path_parts.get("index")
            if index:
                # Comma-separated if the request targets multiple indices
                attributes[ATTRIBUTE.DB_COLLECTION_NAME] = str(index)

    with capture_internal_exceptions():
        # The client only knows which node served a request at the transport
        # layer, so only report the server when there is no ambiguity.
        nodes = list(instance.transport.node_pool.all())
        if len(nodes) == 1:
            attributes[ATTRIBUTE.SERVER_ADDRESS] = nodes[0].config.host
            attributes[ATTRIBUTE.SERVER_PORT] = nodes[0].config.port

    body = kwargs.get("body")
    client_options = sentry_sdk.get_client().options
    if body is not None and client_options["data_collection"]["database_query_data"]:
        with capture_internal_exceptions():
            attributes[ATTRIBUTE.DB_QUERY_TEXT] = json.dumps(body, default=str)

    return name, attributes
