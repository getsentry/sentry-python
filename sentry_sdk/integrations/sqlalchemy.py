from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.traces import Span, SpanStatus
from sentry_sdk.tracing_utils import (
    add_query_source,
    record_sql_queries,
)
from sentry_sdk.utils import (
    capture_internal_exceptions,
    ensure_integration_enabled,
    parse_version,
)

try:
    from sqlalchemy import __version__ as SQLALCHEMY_VERSION  # type: ignore
    from sqlalchemy.engine import Engine  # type: ignore
    from sqlalchemy.event import listen  # type: ignore
except ImportError:
    raise DidNotEnable("SQLAlchemy not installed or incompatible")

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, ContextManager, Optional

    from sentry_sdk._types import Attributes


class SqlalchemyIntegration(Integration):
    identifier = "sqlalchemy"
    origin = f"auto.db.{identifier}"

    @staticmethod
    def setup_once() -> None:
        _check_minimum_version(SqlalchemyIntegration, parse_version(SQLALCHEMY_VERSION))

        listen(Engine, "before_cursor_execute", _before_cursor_execute)
        listen(Engine, "after_cursor_execute", _after_cursor_execute)
        listen(Engine, "handle_error", _handle_error)


@ensure_integration_enabled(SqlalchemyIntegration)
def _before_cursor_execute(
    conn: "Any",
    cursor: "Any",
    statement: "Any",
    parameters: "Any",
    context: "Any",
    executemany: bool,
    *args: "Any",
) -> None:
    db_attributes: "Attributes" = {}
    with capture_internal_exceptions():
        db_attributes = _get_db_attributes(conn)

    ctx_mgr = record_sql_queries(
        cursor,
        statement,
        parameters,
        paramstyle=context and context.dialect and context.dialect.paramstyle or None,
        executemany=executemany,
        span_origin=SqlalchemyIntegration.origin,
        attributes=db_attributes,
    )
    context._sentry_sql_span_manager = ctx_mgr

    span = ctx_mgr.__enter__()

    if span is not None:
        context._sentry_sql_span = span


@ensure_integration_enabled(SqlalchemyIntegration)
def _after_cursor_execute(
    conn: "Any",
    cursor: "Any",
    statement: "Any",
    parameters: "Any",
    context: "Any",
    *args: "Any",
) -> None:
    ctx_mgr: "Optional[ContextManager[Any]]" = getattr(
        context, "_sentry_sql_span_manager", None
    )

    # Record query source immediately before span is finished: accurate end timestamp and before the span is flushed.
    span: "Optional[Span]" = getattr(context, "_sentry_sql_span", None)
    if span is not None:
        with capture_internal_exceptions():
            add_query_source(span)

    if ctx_mgr is not None:
        context._sentry_sql_span_manager = None
        ctx_mgr.__exit__(None, None, None)


def _handle_error(context: "Any", *args: "Any") -> None:
    execution_context = context.execution_context
    if execution_context is None:
        return

    span: "Optional[Span]" = getattr(execution_context, "_sentry_sql_span", None)

    if span is not None:
        span.status = SpanStatus.ERROR

    # _after_cursor_execute does not get called for crashing SQL stmts. Judging
    # from SQLAlchemy codebase it does seem like any error coming into this
    # handler is going to be fatal.
    ctx_mgr: "Optional[ContextManager[Any]]" = getattr(
        execution_context, "_sentry_sql_span_manager", None
    )

    if ctx_mgr is not None:
        execution_context._sentry_sql_span_manager = None
        ctx_mgr.__exit__(None, None, None)


# See: https://docs.sqlalchemy.org/en/20/dialects/index.html
def _get_db_system(name: str) -> "Optional[str]":
    name = str(name)

    if "sqlite" in name:
        return "sqlite"

    if "postgres" in name:
        return "postgresql"

    if "mariadb" in name:
        return "mariadb"

    if "mysql" in name:
        return "mysql"

    if "oracle" in name:
        return "oracle"

    if "snowflake" in name:
        return "snowflake"

    if "clickhouse" in name:
        return "clickhouse"

    if "mongodb" in name:
        return "mongodb"

    if "cockroachdb" in name:
        return "cockroachdb"

    return None


def _get_db_attributes(conn: "Any") -> "Attributes":
    attributes: "Attributes" = {}

    db_system = _get_db_system(conn.engine.name)

    if db_system is not None:
        attributes[ATTRIBUTE.DB_SYSTEM_NAME] = db_system

    try:
        driver = conn.dialect.driver
        if driver:
            attributes[ATTRIBUTE.DB_DRIVER_NAME] = driver
    except Exception:
        pass

    if conn.engine.url is None:
        return attributes

    db_name = conn.engine.url.database
    if db_name is not None:
        attributes[ATTRIBUTE.DB_NAMESPACE] = db_name

    server_address = conn.engine.url.host
    if server_address is not None:
        attributes[ATTRIBUTE.SERVER_ADDRESS] = server_address

    server_port = conn.engine.url.port
    if server_port is not None:
        attributes[ATTRIBUTE.SERVER_PORT] = server_port

    return attributes
