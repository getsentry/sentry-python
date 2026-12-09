from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk._batcher import Batcher
from sentry_sdk.utils import serialize_attribute

if TYPE_CHECKING:
    from typing import Any

    from sentry_sdk._types import Log


class LogBatcher(Batcher["Log"]):
    MAX_BEFORE_FLUSH = 100
    MAX_BEFORE_DROP = 1_000
    FLUSH_WAIT_TIME = 5.0

    TYPE = "log"
    CLIENT_REPORT_TYPE = "log_item"
    CONTENT_TYPE = "application/vnd.sentry.items.log+json"

    @staticmethod
    def _to_transport_format(item: "Log") -> "Any":
        if ATTRIBUTE.SENTRY_SEVERITY_NUMBER not in item["attributes"]:
            item["attributes"][ATTRIBUTE.SENTRY_SEVERITY_NUMBER] = item[
                "severity_number"
            ]
        if ATTRIBUTE.SENTRY_SEVERITY_TEXT not in item["attributes"]:
            item["attributes"][ATTRIBUTE.SENTRY_SEVERITY_TEXT] = item["severity_text"]

        res = {
            "timestamp": int(item["time_unix_nano"]) / 1.0e9,
            "level": str(item["severity_text"]),
            "body": str(item["body"]),
            "attributes": {
                k: serialize_attribute(v) for (k, v) in item["attributes"].items()
            },
        }

        if item.get("trace_id") is not None:
            res["trace_id"] = item["trace_id"]

        if item.get("span_id") is not None:
            res["span_id"] = item["span_id"]

        return res
