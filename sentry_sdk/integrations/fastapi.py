from copy import copy, deepcopy
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.integrations import DidNotEnable, _check_minimum_version
from sentry_sdk.traces import (
    SegmentNameSource,
    Span,
    get_current_span,
)
from sentry_sdk.utils import (
    parse_version,
)

if TYPE_CHECKING:
    from typing import Any, Awaitable, Callable, Dict

    from sentry_sdk._types import Event

try:
    from sentry_sdk.integrations.starlette import (
        StarletteIntegration,
        StarletteRequestExtractor,
        _get_cached_request_body_attribute,
        _wrap_sync_handler,
    )
except DidNotEnable:
    raise DidNotEnable("Starlette is not installed or incompatible")

try:
    import fastapi  # type: ignore
    from fastapi import __version__ as FASTAPI_VERSION
except ImportError:
    raise DidNotEnable("FastAPI is not installed or incompatible")


_DEFAULT_TRANSACTION_NAME = "generic FastAPI request"


class FastApiIntegration(StarletteIntegration):
    identifier = "fastapi"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(FASTAPI_VERSION)
        _check_minimum_version(FastApiIntegration, version)

        patch_get_request_handler()
        patch_run_endpoint_function()


async def _wrap_async_handler(
    handler: "Callable[..., Awaitable[Any]]", *args: "Any", **kwargs: "Any"
) -> "Any":
    """
    Wraps an asynchronous handler function to attach request info to errors and the server segment span.
    The request body cached on the Starlette Request object is attached to streamed spans, but consuming the request body in the event
    processor can still cause application hangs.
    """
    client = sentry_sdk.get_client()
    integration = client.get_integration(FastApiIntegration)
    if integration is None:
        return await handler(*args, **kwargs)

    request = args[0]

    route = request.scope.get("route")

    route_path = None
    if route:
        # FastAPI >= 0.137 stores the prefix-resolved path on an
        # effective_route_context in scope["fastapi"], while
        # scope["route"].path holds the unprefixed original.
        # Prefer the effective context path when available.
        effective_route_context = request.scope.get("fastapi", {}).get(
            "effective_route_context"
        )
        context_path = getattr(effective_route_context, "path", None)

        if context_path:
            route_path = context_path
        else:
            path = getattr(route, "path", None)
            if path is not None:
                route_path = path

    server_span = sentry_sdk.get_current_scope()._server_segment_span
    if server_span is not None and route_path is not None:
        server_span.set_attribute(ATTRIBUTE.HTTP_ROUTE, route_path)

    sentry_sdk.get_current_scope().set_transaction_name(
        route_path if route_path is not None else _DEFAULT_TRANSACTION_NAME,
        source=SegmentNameSource.ROUTE,
    )
    sentry_scope = sentry_sdk.get_isolation_scope()
    extractor = StarletteRequestExtractor(request)

    def _make_request_event_processor(
        req: "Any", integration: "Any"
    ) -> "Callable[[Event, Dict[str, Any]], Event]":
        def event_processor(event: "Event", hint: "Dict[str, Any]") -> "Event":
            # Extract information from request
            request_info = event.get("request", {})

            info = extractor.extract_request_info()
            if info:
                if "cookies" in info:
                    request_info["cookies"] = info["cookies"]
                if "data" in info:
                    attach_request_data = (
                        "incoming_request"
                        in client.options["data_collection"]["http_bodies"]
                    )

                    if attach_request_data:
                        request_info["data"] = info["data"]
            event["request"] = deepcopy(request_info)

            return event

        return event_processor

    sentry_scope._name = FastApiIntegration.identifier
    sentry_scope.add_event_processor(
        _make_request_event_processor(request, integration)
    )

    try:
        return await handler(*args, **kwargs)
    finally:
        current_span = get_current_span()

        if type(current_span) is Span:
            attach_request_data = (
                "incoming_request" in client.options["data_collection"]["http_bodies"]
            )

            if attach_request_data:
                request_body = _get_cached_request_body_attribute(
                    client=client, request=request
                )
                if request_body:
                    current_span._segment.set_attribute(
                        ATTRIBUTE.HTTP_REQUEST_BODY_DATA,
                        request_body,
                    )


def patch_get_request_handler() -> None:
    old_get_request_handler = fastapi.routing.get_request_handler

    def _sentry_get_request_handler(*args: "Any", **kwargs: "Any") -> "Any":
        old_app = old_get_request_handler(*args, **kwargs)

        async def _sentry_app(*args: "Any", **kwargs: "Any") -> "Any":
            return await _wrap_async_handler(old_app, *args, **kwargs)

        return _sentry_app

    fastapi.routing.get_request_handler = _sentry_get_request_handler


def patch_run_endpoint_function() -> None:
    old_run_endpoint_function = fastapi.routing.run_endpoint_function

    async def _sentry_run_endpoint_function(*args: "Any", **kwargs: "Any") -> "Any":
        dependant = kwargs.get("dependant")
        if (
            sentry_sdk.get_client().get_integration(FastApiIntegration) is None
            or kwargs.get("is_coroutine", True)
            or dependant is None
            or dependant.call is None
        ):
            return await old_run_endpoint_function(*args, **kwargs)

        # Sync endpoints run in a threadpool worker, not on the event loop thread
        # the server segment was started on. Wrap the endpoint so that the worker
        # thread is recorded as the active thread. Copy the dependant instead of
        # mutating it, since it's shared across requests.
        dependant = copy(dependant)
        dependant.call = _wrap_sync_handler(dependant.call)
        kwargs["dependant"] = dependant

        return await old_run_endpoint_function(*args, **kwargs)

    fastapi.routing.run_endpoint_function = _sentry_run_endpoint_function
