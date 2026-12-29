from __future__ import annotations

import contextlib
import re
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterator, Optional, TypeVar

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.traces import Span
from sentry_sdk.tracing_utils import (
    add_query_source,
    record_sql_queries,
)
from sentry_sdk.utils import (
    capture_internal_exceptions,
    parse_version,
)

try:
    import asyncpg  # type: ignore
    from asyncpg.cursor import (  # type: ignore
        BaseCursor,
        Cursor,
        CursorIterator,
    )

except ImportError:
    raise DidNotEnable("asyncpg not installed or incompatible")

if TYPE_CHECKING:
    from sentry_sdk._types import Attributes


class AsyncPGIntegration(Integration):
    identifier = "asyncpg"
    origin = f"auto.db.{identifier}"

    @staticmethod
    def setup_once() -> None:
        # asyncpg.__version__ is a string containing the semantic version in the form of "<major>.<minor>.<patch>"
        asyncpg_version = parse_version(asyncpg.__version__)
        _check_minimum_version(AsyncPGIntegration, asyncpg_version)

        asyncpg.Connection.execute = _wrap_execute(
            asyncpg.Connection.execute,
        )

        asyncpg.Connection._execute = _wrap_connection_method(
            asyncpg.Connection._execute
        )
        asyncpg.Connection._executemany = _wrap_connection_method(
            asyncpg.Connection._executemany, executemany=True
        )
        asyncpg.Connection.prepare = _wrap_connection_method(asyncpg.Connection.prepare)

        BaseCursor._bind_exec = _wrap_cursor_method(BaseCursor._bind_exec)
        BaseCursor._exec = _wrap_cursor_method(BaseCursor._exec)

        asyncpg.connect_utils._connect_addr = _wrap_connect_addr(
            asyncpg.connect_utils._connect_addr
        )


T = TypeVar("T")


def _normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", query).strip()


def _wrap_execute(f: "Callable[..., Awaitable[T]]") -> "Callable[..., Awaitable[T]]":
    async def _inner(*args: "Any", **kwargs: "Any") -> "T":
        client = sentry_sdk.get_client()
        if client.get_integration(AsyncPGIntegration) is None:
            return await f(*args, **kwargs)

        # Avoid recording calls to _execute twice.
        # Calls to Connection.execute with args also call
        # Connection._execute, which is recorded separately
        # args[0] = the connection object, args[1] is the query
        if len(args) > 2:
            return await f(*args, **kwargs)

        query = _normalize_query(args[1])
        with record_sql_queries(
            cursor=None,
            query=query,
            params_list=None,
            paramstyle=None,
            executemany=False,
            span_origin=AsyncPGIntegration.origin,
        ) as span:
            res = await f(*args, **kwargs)
            if span is None:
                return res

            with capture_internal_exceptions():
                add_query_source(span)

        return res

    return _inner


SubCursor = TypeVar("SubCursor", bound=BaseCursor)


@contextlib.contextmanager
def _record(
    cursor: "SubCursor | None",
    query: str,
    params_list: "tuple[Any, ...] | None",
    *,
    executemany: bool = False,
    attributes: "Optional[Attributes]" = None,
) -> "Iterator[Optional[Span]]":
    client = sentry_sdk.get_client()
    integration = client.get_integration(AsyncPGIntegration)
    if (
        integration is not None
        and not client.options["data_collection"]["database_query_data"]
    ):
        params_list = None

    param_style = "pyformat" if params_list else None

    query = _normalize_query(query)
    with record_sql_queries(
        cursor=cursor,
        query=query,
        params_list=params_list,
        paramstyle=param_style,
        executemany=executemany,
        record_cursor_repr=cursor is not None,
        span_origin=AsyncPGIntegration.origin,
        attributes=attributes,
    ) as span:
        yield span


def _wrap_connection_method(
    f: "Callable[..., Awaitable[T]]", *, executemany: bool = False
) -> "Callable[..., Awaitable[T]]":
    async def _inner(*args: "Any", **kwargs: "Any") -> "T":
        if sentry_sdk.get_client().get_integration(AsyncPGIntegration) is None:
            return await f(*args, **kwargs)
        query = args[1]
        params_list = args[2] if len(args) > 2 else None

        db_attributes: "Attributes" = {}
        with capture_internal_exceptions():
            db_attributes = _get_db_attributes(args[0])

        with _record(
            None,
            query,
            params_list,
            executemany=executemany,
            attributes=db_attributes,
        ) as span:
            res = await f(*args, **kwargs)
            if span is None:
                return res

            with capture_internal_exceptions():
                add_query_source(span)

        return res

    return _inner


def _wrap_cursor_method(
    f: "Callable[..., Awaitable[T]]",
) -> "Callable[..., Awaitable[T]]":
    async def _inner(*args: "Any", **kwargs: "Any") -> "T":
        if sentry_sdk.get_client().get_integration(AsyncPGIntegration) is None:
            return await f(*args, **kwargs)

        cursor = args[0]
        if type(cursor) is CursorIterator:
            span_op_override_value = OP.DB_CURSOR_ITERATOR
        elif type(cursor) is Cursor:
            span_op_override_value = OP.DB_CURSOR_FETCH
        else:
            span_op_override_value = None

        query = _normalize_query(cursor._query)

        db_attributes: "Attributes" = {}
        with capture_internal_exceptions():
            db_attributes = _get_db_attributes(cursor._connection)

        with record_sql_queries(
            cursor=cursor,
            query=query,
            params_list=None,
            paramstyle=None,
            executemany=False,
            record_cursor_repr=True,
            span_origin=AsyncPGIntegration.origin,
            span_op_override_value=span_op_override_value,
            attributes=db_attributes,
        ) as span:
            res = await f(*args, **kwargs)
            if span is None:
                return res

            with capture_internal_exceptions():
                add_query_source(span)

        return res

    return _inner


def _wrap_connect_addr(
    f: "Callable[..., Awaitable[T]]",
) -> "Callable[..., Awaitable[T]]":
    async def _inner(*args: "Any", **kwargs: "Any") -> "T":
        client = sentry_sdk.get_client()
        if client.get_integration(AsyncPGIntegration) is None:
            return await f(*args, **kwargs)

        user = kwargs["params"].user
        database = kwargs["params"].database
        addr = kwargs.get("addr")

        span_attributes = {
            ATTRIBUTE.SENTRY_OP: OP.DB,
            ATTRIBUTE.SENTRY_ORIGIN: AsyncPGIntegration.origin,
            ATTRIBUTE.DB_SYSTEM_NAME: "postgresql",
            ATTRIBUTE.DB_USER: user,
            ATTRIBUTE.DB_NAMESPACE: database,
            ATTRIBUTE.DB_DRIVER_NAME: "asyncpg",
        }
        if addr:
            try:
                span_attributes[ATTRIBUTE.SERVER_ADDRESS] = addr[0]
                span_attributes[ATTRIBUTE.SERVER_PORT] = addr[1]
            except IndexError:
                pass

        with capture_internal_exceptions():
            sentry_sdk.add_breadcrumb(
                message="connect", category="query", data=span_attributes
            )

        if sentry_sdk.get_current_span() is None:
            return await f(*args, **kwargs)

        with sentry_sdk.start_span(name="connect", attributes=span_attributes):
            return await f(*args, **kwargs)

    return _inner


def _get_db_attributes(conn: "Any") -> "Attributes":
    addr = conn._addr
    database = conn._params.database
    user = conn._params.user

    attributes: "Attributes" = {
        ATTRIBUTE.DB_SYSTEM_NAME: "postgresql",
        ATTRIBUTE.DB_DRIVER_NAME: "asyncpg",
    }
    if addr:
        try:
            attributes[ATTRIBUTE.SERVER_ADDRESS] = addr[0]
            attributes[ATTRIBUTE.SERVER_PORT] = addr[1]
        except IndexError:
            pass

    if database:
        attributes[ATTRIBUTE.DB_NAMESPACE] = database

    if user:
        attributes[ATTRIBUTE.DB_USER] = user

    return attributes
