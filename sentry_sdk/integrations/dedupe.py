from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.integrations import Integration
from sentry_sdk.scope import add_global_event_processor
from sentry_sdk.utils import capture_internal_exceptions, logger

if TYPE_CHECKING:
    from typing import Optional

    from sentry_sdk._types import Event, Hint


class DedupeIntegration(Integration):
    identifier = "dedupe"

    @staticmethod
    def setup_once() -> None:
        @add_global_event_processor
        def processor(event: "Event", hint: "Optional[Hint]") -> "Optional[Event]":
            if hint is None:
                return event

            integration = sentry_sdk.get_client().get_integration(DedupeIntegration)
            if integration is None:
                return event

            exc_info = hint.get("exc_info", None)
            if exc_info is None:
                return event

            exc = exc_info[1]

            if getattr(exc, "_handled_by_sentry", False):
                # The exception might have been captured as handled first, e.g.
                # logged and then re-raised. We don't want to report it twice,
                # but the session should still reflect that it crashed.
                with capture_internal_exceptions():
                    session = sentry_sdk.get_isolation_scope()._session
                    if session is not None:
                        exceptions = (event.get("exception") or {}).get("values") or ()
                        for error in exceptions:
                            mechanism = error.get("mechanism") or {}
                            if mechanism.get("handled") is False:
                                session.update(status="crashed")
                                break

                logger.info("DedupeIntegration dropped duplicated error event %s", exc)
                return None
            else:
                with capture_internal_exceptions():
                    exc._handled_by_sentry = True
                return event
