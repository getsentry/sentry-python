import functools
from typing import TYPE_CHECKING, TypeVar

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.utils import capture_internal_exceptions

# Hack to get new Python features working in older versions
# without introducing a hard dependency on `typing_extensions`
# from: https://stackoverflow.com/a/71944042/300572
if TYPE_CHECKING:
    from typing import Any, Callable, Optional, ParamSpec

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
    from clickhouse_driver import VERSION  # type: ignore[import-not-found]
    from clickhouse_driver.client import Client  # type: ignore[import-not-found]
    from clickhouse_driver.connection import (  # type: ignore[import-not-found]
        Connection,
    )

except ImportError:
    raise DidNotEnable("clickhouse-driver not installed or incompatible")


class ClickhouseDriverIntegration(Integration):
    identifier = "clickhouse_driver"
    origin = f"auto.db.{identifier}"

    @staticmethod
    def setup_once() -> None:
        _check_minimum_version(ClickhouseDriverIntegration, VERSION)

        # Every query is done using the Connection's `send_query` function
        Connection.send_query = _wrap_start(Connection.send_query)

        # Every query ends either with the Client's `receive_end_of_query` (no result expected)
        # or its `receive_result` (result expected)
        Client.receive_end_of_query = _wrap_end(Client.receive_end_of_query)
        if hasattr(Client, "receive_end_of_insert_query"):
            # In 0.2.7, insert queries are handled separately via `receive_end_of_insert_query`
            Client.receive_end_of_insert_query = _wrap_end(
                Client.receive_end_of_insert_query
            )
        Client.receive_result = _wrap_end(Client.receive_result)


P = ParamSpec("P")
T = TypeVar("T")


def _wrap_start(f: "Callable[P, T]") -> "Callable[P, T]":
    @functools.wraps(f)
    def _inner(*args: "P.args", **kwargs: "P.kwargs") -> "T":
        client = sentry_sdk.get_client()
        if client.get_integration(ClickhouseDriverIntegration) is None:
            return f(*args, **kwargs)

        connection: "Connection" = args[0]
        query = args[1]

        span = None
        if sentry_sdk.get_current_span() is not None:
            db_attributes: "Attributes" = {}
            with capture_internal_exceptions():
                db_attributes = _get_db_attributes(connection)

            span = sentry_sdk.start_span(
                name=query,
                attributes={
                    **db_attributes,
                    ATTRIBUTE.SENTRY_OP: OP.DB,
                    ATTRIBUTE.SENTRY_ORIGIN: ClickhouseDriverIntegration.origin,
                    ATTRIBUTE.DB_QUERY_TEXT: str(query),
                },
            )

        connection._query = query
        connection._breadcrumb_data = {
            SPANDATA.DB_SYSTEM: "clickhouse",
            SPANDATA.DB_NAME: connection.database,
            SPANDATA.DB_DRIVER_NAME: "clickhouse-driver",
            SPANDATA.SERVER_ADDRESS: connection.host,
            SPANDATA.SERVER_PORT: connection.port,
            SPANDATA.DB_USER: connection.user,
        }

        connection._sentry_span = span

        # run the original code
        ret = f(*args, **kwargs)

        return ret

    return _inner


def _wrap_end(f: "Callable[P, T]") -> "Callable[P, T]":
    def _inner_end(*args: "P.args", **kwargs: "P.kwargs") -> "T":
        res = f(*args, **kwargs)
        instance: "Client" = args[0]

        query = getattr(instance.connection, "_query", None)
        breadcrumb_data: "Optional[dict[str, Any]]" = getattr(
            instance.connection, "_breadcrumb_data", None
        )

        if query is not None and breadcrumb_data is not None:
            client_options = sentry_sdk.get_client().options
            if client_options["data_collection"]["database_query_data"]:
                breadcrumb_data = {"db.result": res, **breadcrumb_data}

            sentry_sdk.get_isolation_scope().add_breadcrumb(
                message=query,
                category="query",
                data=breadcrumb_data,
            )

        span = getattr(instance.connection, "_sentry_span", None)

        if span is None:
            return res

        span.end()

        return res

    return _inner_end


def _get_db_attributes(connection: "Connection") -> "Attributes":
    return {
        ATTRIBUTE.DB_SYSTEM_NAME: "clickhouse",
        ATTRIBUTE.DB_NAMESPACE: connection.database,
        ATTRIBUTE.DB_DRIVER_NAME: "clickhouse-driver",
        ATTRIBUTE.SERVER_ADDRESS: connection.host,
        ATTRIBUTE.SERVER_PORT: connection.port,
        ATTRIBUTE.DB_USER: connection.user,
    }
