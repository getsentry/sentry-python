import sys
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk._werkzeug import _get_headers, get_host
from sentry_sdk.consts import OP
from sentry_sdk.data_collection import _apply_data_collection_filtering_to_query_string
from sentry_sdk.integrations._wsgi_common import (
    DEFAULT_HTTP_METHODS_TO_CAPTURE,
    _filter_headers,
)
from sentry_sdk.scope import Scope, use_isolation_scope, use_scope
from sentry_sdk.sessions import track_session
from sentry_sdk.traces import SegmentNameSource
from sentry_sdk.utils import (
    _is_localhost,
    capture_internal_exceptions,
    event_from_exception,
    reraise,
)

if TYPE_CHECKING:
    from typing import (
        Any,
        Callable,
        Dict,
        Iterator,
        Optional,
        Protocol,
        Tuple,
        TypeVar,
        Union,
    )

    from sentry_sdk._types import Event, EventProcessor
    from sentry_sdk.traces import Span
    from sentry_sdk.utils import ExcInfo

    WsgiResponseIter = TypeVar("WsgiResponseIter")
    WsgiResponseHeaders = TypeVar("WsgiResponseHeaders")
    WsgiExcInfo = TypeVar("WsgiExcInfo")

    class StartResponse(Protocol):
        def __call__(  # type: ignore[type-var]
            self,
            status: str,
            response_headers: "WsgiResponseHeaders",
            exc_info: "Optional[WsgiExcInfo]" = None,
        ) -> "WsgiResponseIter":
            pass


_wsgi_middleware_applied: "ContextVar[bool]" = ContextVar(
    "sentry_wsgi_middleware_applied"
)
_DEFAULT_TRANSACTION_NAME = "generic WSGI request"


def wsgi_decoding_dance(s: str, charset: str = "utf-8", errors: str = "replace") -> str:
    return s.encode("latin1").decode(charset, errors)


def get_request_url(
    environ: "Dict[str, str]", use_x_forwarded_for: bool = False
) -> str:
    """Return the absolute URL without query string for the given WSGI
    environment."""
    script_name = environ.get("SCRIPT_NAME", "").rstrip("/")
    path_info = environ.get("PATH_INFO", "").lstrip("/")
    path = f"{script_name}/{path_info}"

    scheme = environ.get("wsgi.url_scheme")
    if use_x_forwarded_for:
        scheme = environ.get("HTTP_X_FORWARDED_PROTO", scheme)

    return "%s://%s/%s" % (
        scheme,
        get_host(environ, use_x_forwarded_for),
        wsgi_decoding_dance(path).lstrip("/"),
    )


class SentryWsgiMiddleware:
    __slots__ = (
        "app",
        "use_x_forwarded_for",
        "span_origin",
        "http_methods_to_capture",
        "is_streamed",
    )

    def __init__(
        self,
        app: "Callable[[Dict[str, str], Callable[..., Any]], Any]",
        use_x_forwarded_for: bool = False,
        span_origin: str = "manual",
        http_methods_to_capture: "Tuple[str, ...]" = DEFAULT_HTTP_METHODS_TO_CAPTURE,
        is_streamed: "Optional[Callable[[Any], bool]]" = None,
    ) -> None:
        self.app = app
        self.use_x_forwarded_for = use_x_forwarded_for
        self.span_origin = span_origin
        self.http_methods_to_capture = http_methods_to_capture
        # WSGI can't tell whether a body is streamed, only the framework knows.
        self.is_streamed = is_streamed

    def __call__(
        self, environ: "Dict[str, str]", start_response: "Callable[..., Any]"
    ) -> "Any":
        if _wsgi_middleware_applied.get(False):
            return self.app(environ, start_response)

        client = sentry_sdk.get_client()

        _wsgi_middleware_applied.set(True)
        try:
            with sentry_sdk.isolation_scope() as scope:
                with track_session(scope, session_mode="request"):
                    with capture_internal_exceptions():
                        scope.clear_breadcrumbs()
                        scope._name = "wsgi"
                        scope.add_event_processor(
                            _make_wsgi_event_processor(
                                environ, self.use_x_forwarded_for
                            )
                        )

                    scope.set_attribute(
                        ATTRIBUTE.SENTRY_IS_LOCALHOST,
                        _is_localhost(
                            client_ip=get_client_ip(environ),
                            url_host=environ.get("SERVER_NAME")
                            if not environ.get("HTTP_HOST")
                            else None,
                            host_header=environ.get("HTTP_HOST"),
                            forwarded_host_header=environ.get("HTTP_X_FORWARDED_HOST"),
                        ),
                    )
                    if environ.get("HTTP_USER_AGENT"):
                        scope.set_attribute(
                            ATTRIBUTE.USER_AGENT_ORIGINAL,
                            environ["HTTP_USER_AGENT"],
                        )

                    method = environ.get("REQUEST_METHOD", "").upper()

                    span: "Optional[Span]" = None
                    if method in self.http_methods_to_capture:
                        sentry_sdk.continue_trace(dict(_get_headers(environ)))
                        Scope.set_custom_sampling_context({"wsgi_environ": environ})

                        if client.options["data_collection"]["user_info"]:
                            client_ip = get_client_ip(environ)
                            if client_ip:
                                scope.set_attribute(
                                    ATTRIBUTE.USER_IP_ADDRESS, client_ip
                                )

                        request_attributes: "Dict[str, Any]" = {}
                        with capture_internal_exceptions():
                            request_attributes = _get_request_attributes(
                                environ, self.use_x_forwarded_for
                            )

                        span = sentry_sdk.start_span(
                            name=_DEFAULT_TRANSACTION_NAME,
                            attributes={
                                **request_attributes,
                                ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE: SegmentNameSource.ROUTE,
                                ATTRIBUTE.SENTRY_ORIGIN: self.span_origin,
                                ATTRIBUTE.SENTRY_OP: OP.HTTP_SERVER,
                            },
                            parent_span=None,
                        )
                        scope.get_current_scope()._server_segment_span = span

                    try:
                        response = self.app(
                            environ,
                            partial(_sentry_start_response, start_response, span),
                        )
                    except BaseException:
                        exc_info = _capture_exception()
                        if span is not None:
                            span.__exit__(*exc_info)
                        reraise(*exc_info)

                    is_file_response = (
                        environ.get("wsgi.file_wrapper")
                        and getattr(response, "fileno", None) is not None
                    )

                    streaming_scope = None
                    if span is not None:
                        if (
                            not is_file_response
                            and self.is_streamed is not None
                            and self.is_streamed(response)
                        ):
                            # The server reads the body after we return. The span is
                            # still active on this scope, so the body has to run in it.
                            streaming_scope = scope.get_current_scope()
                        else:
                            span.end()
        finally:
            _wsgi_middleware_applied.set(False)

        # Within the uWSGI subhandler, the use of the "offload" mechanism for file responses
        # is determined by a pointer equality check on the response object
        # (see https://github.com/unbit/uwsgi/blob/8d116f7ea2b098c11ce54d0b3a561c54dcd11929/plugins/python/wsgi_subhandler.c#L278).
        #
        # If we were to return a _ScopedResponse, this would cause the check to always fail
        # since it's checking the files are exactly the same.
        #
        # To avoid this and ensure that the offloading mechanism works as expected when it's
        # enabled, we check if the response is a file-like object (determined by the presence
        # of `fileno`), if the wsgi.file_wrapper is available in the environment (as if so,
        # it would've been used in handling the file in the response).
        #
        # Even if the offload mechanism is not enabled, there are optimizations that uWSGI does for file-like objects,
        # so we want to make sure we don't interfere with those either.
        #
        # If all conditions are met, we return the original response object directly,
        # allowing uWSGI to handle it as intended.
        if is_file_response:
            return response

        if streaming_scope is not None:
            return _ScopedResponse(scope, response, streaming_scope, span)

        return _ScopedResponse(scope, response)


def _sentry_start_response(  # type: ignore[type-var]
    old_start_response: "StartResponse",
    span: "Optional[Union[Span]]",
    status: str,
    response_headers: "WsgiResponseHeaders",
    exc_info: "Optional[WsgiExcInfo]" = None,
) -> "WsgiResponseIter":
    with capture_internal_exceptions():
        status_int = int(status.split(" ", 1)[0])
        if span is not None:
            span.status = "error" if status_int >= 400 else "ok"
            span.set_attribute(ATTRIBUTE.HTTP_RESPONSE_STATUS_CODE, status_int)

    if exc_info is None:
        # The Django Rest Framework WSGI test client, and likely other
        # (incorrect) implementations, cannot deal with the exc_info argument
        # if one is present. Avoid providing a third argument if not necessary.
        return old_start_response(status, response_headers)
    else:
        return old_start_response(status, response_headers, exc_info)


def _get_environ(environ: "Dict[str, str]") -> "Iterator[Tuple[str, str]]":
    """
    Returns our explicitly included environment variables we want to
    capture (server name, port and remote addr if user info collection is enabled).
    """
    keys = ["SERVER_NAME", "SERVER_PORT"]
    client_options = sentry_sdk.get_client().options

    # make debugging of proxy setup easier. Proxy headers are
    # in headers.
    if client_options["data_collection"]["user_info"]:
        keys += ["REMOTE_ADDR"]

    for key in keys:
        if key in environ:
            yield key, environ[key]


def get_client_ip(environ: "Dict[str, str]") -> "Optional[Any]":
    """
    Infer the user IP address from various headers. This cannot be used in
    security sensitive situations since the value may be forged from a client,
    but it's good enough for the event payload.
    """
    try:
        return environ["HTTP_X_FORWARDED_FOR"].split(",")[0].strip()
    except (KeyError, IndexError):
        pass

    try:
        return environ["HTTP_X_REAL_IP"]
    except KeyError:
        pass

    return environ.get("REMOTE_ADDR")


def _capture_exception() -> "ExcInfo":
    """
    Captures the current exception and sends it to Sentry.
    Returns the ExcInfo tuple to it can be reraised afterwards.
    """
    exc_info = sys.exc_info()
    e = exc_info[1]

    # SystemExit(0) is the only uncaught exception that is expected behavior
    should_skip_capture = isinstance(e, SystemExit) and e.code in (0, None)
    if not should_skip_capture:
        event, hint = event_from_exception(
            exc_info,
            mechanism={"type": "wsgi", "handled": False},
        )
        sentry_sdk.capture_event(event, hint=hint)

    return exc_info


class _ScopedResponse:
    """
    Users a separate scope for each response chunk.

    This will make WSGI apps more tolerant against:
    - WSGI servers streaming responses from a different thread/from
      different threads than the one that called start_response
    - close() not being called
    - WSGI servers streaming responses interleaved from the same thread
    """

    __slots__ = ("_response", "_scope", "_current_scope", "_span")

    def __init__(
        self,
        scope: "sentry_sdk.scope.Scope",
        response: "Iterator[bytes]",
        current_scope: "Optional[sentry_sdk.scope.Scope]" = None,
        span: "Optional[Span]" = None,
    ) -> None:
        self._scope = scope
        self._response = response
        # Only set if the response is streamed: the request's span, which we end
        # once the body is done, and the current scope it is active on.
        self._current_scope = current_scope
        self._span = span

    @contextmanager
    def _use_scopes(self) -> "Iterator[None]":
        with use_isolation_scope(self._scope) as scope:
            with use_scope(self._current_scope or scope.get_current_scope()):
                yield

    def _end_span(self, *exc_info: "Any") -> None:
        if self._span is not None:
            self._span.__exit__(*(exc_info or (None, None, None)))

    def __iter__(self) -> "Iterator[bytes]":
        iterator = iter(self._response)

        while True:
            with self._use_scopes():
                try:
                    chunk = next(iterator)
                except StopIteration:
                    # Not left to close(), which not every caller calls.
                    self._end_span()
                    break
                except BaseException:
                    exc_info = _capture_exception()
                    self._end_span(*exc_info)
                    reraise(*exc_info)

            yield chunk

    def close(self) -> None:
        with self._use_scopes():
            try:
                self._response.close()  # type: ignore
            except AttributeError:
                pass
            except BaseException:
                exc_info = _capture_exception()
                self._end_span(*exc_info)
                reraise(*exc_info)

            self._end_span()


def _make_wsgi_event_processor(
    environ: "Dict[str, str]", use_x_forwarded_for: bool
) -> "EventProcessor":
    # It's a bit unfortunate that we have to extract and parse the request data
    # from the environ so eagerly, but there are a few good reasons for this.
    #
    # We might be in a situation where the scope never gets torn down
    # properly. In that case we will have an unnecessary strong reference to
    # all objects in the environ (some of which may take a lot of memory) when
    # we're really just interested in a few of them.
    #
    # Keeping the environment around for longer than the request lifecycle is
    # also not necessarily something uWSGI can deal with:
    # https://github.com/unbit/uwsgi/issues/1950

    client_ip = get_client_ip(environ)
    request_url = get_request_url(environ, use_x_forwarded_for)
    query_string = environ.get("QUERY_STRING")
    method = environ.get("REQUEST_METHOD")
    env = dict(_get_environ(environ))
    headers = _filter_headers(dict(_get_headers(environ)))
    client_options = sentry_sdk.get_client().options

    def event_processor(event: "Event", hint: "Dict[str, Any]") -> "Event":
        with capture_internal_exceptions():
            # if the code below fails halfway through we at least have some data
            request_info = event.setdefault("request", {})

            if client_options["data_collection"]["user_info"]:
                user_info = event.setdefault("user", {})
                if client_ip:
                    user_info.setdefault("ip_address", client_ip)

            request_info["url"] = request_url
            request_info["method"] = method
            request_info["env"] = env
            request_info["headers"] = headers

            if query_string:
                filtered_qs = _apply_data_collection_filtering_to_query_string(
                    query_string=query_string,
                    behaviour=client_options["data_collection"]["url_query_params"],
                )
                if filtered_qs:
                    request_info["query_string"] = filtered_qs

        return event

    return event_processor


def _get_request_attributes(
    environ: "Dict[str, str]",
    use_x_forwarded_for: bool = False,
) -> "Dict[str, Any]":
    """
    Return span attributes related to the HTTP request from the WSGI environ.
    """
    attributes: "dict[str, Any]" = {}

    method = environ.get("REQUEST_METHOD")
    if method:
        attributes[ATTRIBUTE.HTTP_REQUEST_METHOD] = method.upper()

    headers = _filter_headers(dict(_get_headers(environ)))
    for header, value in headers.items():
        attributes[f"http.request.header.{header.lower()}"] = [value]

    url_scheme = environ.get("wsgi.url_scheme")
    if url_scheme:
        attributes[ATTRIBUTE.NETWORK_PROTOCOL_NAME] = url_scheme

    server_port = environ.get("SERVER_PORT")
    if server_port:
        try:
            attributes[ATTRIBUTE.SERVER_PORT] = int(server_port)
        except ValueError:
            pass

    client_options = sentry_sdk.get_client().options

    query_string = environ.get("QUERY_STRING")
    filtered_qs = None
    if query_string:
        filtered_qs = _apply_data_collection_filtering_to_query_string(
            query_string=query_string,
            behaviour=client_options["data_collection"]["url_query_params"],
        )
        if filtered_qs:
            attributes[ATTRIBUTE.HTTP_QUERY] = filtered_qs

    path = environ.get("PATH_INFO", "")
    if path:
        attributes[ATTRIBUTE.URL_PATH] = path

    attributes[ATTRIBUTE.URL_FULL] = get_request_url(environ, use_x_forwarded_for)
    if filtered_qs is not None:
        attributes[ATTRIBUTE.URL_FULL] += f"?{filtered_qs}"

    if client_options["data_collection"]["user_info"]:
        client_ip = get_client_ip(environ)
        if client_ip:
            attributes[ATTRIBUTE.CLIENT_ADDRESS] = client_ip

    return attributes
