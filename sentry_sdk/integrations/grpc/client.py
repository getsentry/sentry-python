from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.integrations.grpc.consts import SPAN_ORIGIN

if TYPE_CHECKING:
    from typing import Any, Callable, Iterable, Iterator, Union

try:
    import grpc
    from google.protobuf.message import Message
    from grpc import Call, ClientCallDetails
    from grpc._interceptor import _UnaryOutcome
    from grpc.aio._interceptor import UnaryStreamCall
except ImportError:
    raise DidNotEnable("grpcio is not installed")


class ClientInterceptor(
    grpc.UnaryUnaryClientInterceptor,
    grpc.UnaryStreamClientInterceptor,
):
    def intercept_unary_unary(
        self: "ClientInterceptor",
        continuation: "Callable[[ClientCallDetails, Message], _UnaryOutcome]",
        client_call_details: "ClientCallDetails",
        request: "Message",
    ) -> "_UnaryOutcome":
        method = client_call_details.method  # ty: ignore[missing-attribute]

        if sentry_sdk.get_current_span() is None:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )
            return continuation(client_call_details, request)
        with sentry_sdk.start_span(
            name="unary unary call to %s" % method,
            attributes={
                "sentry.op": OP.GRPC_CLIENT,
                "sentry.origin": SPAN_ORIGIN,
                SPANDATA.RPC_METHOD: method,
            },
        ) as span:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )

            response = continuation(client_call_details, request)
            span.set_attribute(SPANDATA.RPC_RESPONSE_STATUS_CODE, response.code().name)  # ty: ignore[missing-union-attribute]

            return response

    def intercept_unary_stream(
        self: "ClientInterceptor",
        continuation: "Callable[[ClientCallDetails, Message], Union[Iterable[Any], UnaryStreamCall]]",
        client_call_details: "ClientCallDetails",
        request: "Message",
    ) -> "Union[Iterator[Message], Call]":
        method = client_call_details.method  # ty: ignore[missing-attribute]

        if sentry_sdk.get_current_span() is None:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )
            return continuation(client_call_details, request)  # ty: ignore[invalid-explicit-return]

        with sentry_sdk.start_span(
            name="unary stream call to %s" % method,
            attributes={
                "sentry.op": OP.GRPC_CLIENT,
                "sentry.origin": SPAN_ORIGIN,
                SPANDATA.RPC_METHOD: method,
            },
        ):
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )

            return continuation(client_call_details, request)  # ty: ignore[invalid-explicit-return]

    @staticmethod
    def _update_client_call_details_metadata_from_scope(
        client_call_details: "ClientCallDetails",
    ) -> "ClientCallDetails":
        metadata = (
            list(client_call_details.metadata) if client_call_details.metadata else []  # ty: ignore[missing-attribute]
        )
        for (
            key,
            value,
        ) in sentry_sdk.get_current_scope().iter_trace_propagation_headers():
            metadata.append((key, value))

        client_call_details = grpc._interceptor._ClientCallDetails(  # ty: ignore[possibly-missing-submodule]
            method=client_call_details.method,  # ty: ignore[missing-attribute]
            timeout=client_call_details.timeout,  # ty: ignore[missing-attribute]
            metadata=metadata,
            credentials=client_call_details.credentials,  # ty: ignore[missing-attribute]
            wait_for_ready=client_call_details.wait_for_ready,  # ty: ignore[missing-attribute]
            compression=client_call_details.compression,  # ty: ignore[missing-attribute]
        )

        return client_call_details
