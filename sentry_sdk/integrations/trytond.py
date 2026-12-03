from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.integrations.logging import ignore_logger_for_events
from sentry_sdk.integrations.wsgi import SentryWsgiMiddleware
from sentry_sdk.utils import (
    ensure_integration_enabled,
    event_from_exception,
    parse_version,
)

if TYPE_CHECKING:
    from typing import Any

try:
    from trytond import __version__ as TRYTOND_VERSION  # type: ignore
    from trytond.exceptions import TrytonException  # type: ignore
    from trytond.wsgi import app  # type: ignore
except ImportError:
    raise DidNotEnable("Trytond is not installed or incompatible")

# TODO: trytond-worker, trytond-cron and trytond-admin integrations


class TrytondWSGIIntegration(Integration):
    identifier = "trytond_wsgi"
    origin = f"auto.http.{identifier}"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(TRYTOND_VERSION)
        _check_minimum_version(TrytondWSGIIntegration, version, "trytond")

        ignore_logger_for_events("trytond.wsgi")

        app.wsgi_app = SentryWsgiMiddleware(
            app.wsgi_app,
            span_origin=TrytondWSGIIntegration.origin,
        )

        @ensure_integration_enabled(TrytondWSGIIntegration)
        def error_handler(e: Exception) -> None:
            if isinstance(e, TrytonException):
                return
            else:
                event, hint = event_from_exception(
                    e,
                    mechanism={"type": "trytond", "handled": False},
                )
                sentry_sdk.capture_event(event, hint=hint)

        @app.error_handler
        def _(app: "Any", request: "Any", e: Exception) -> None:
            error_handler(e)
