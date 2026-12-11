import os
import threading
from collections import deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk._batcher import Batcher
from sentry_sdk.envelope import Envelope
from sentry_sdk.utils import format_timestamp, serialize_attribute

if TYPE_CHECKING:
    from typing import Any, Callable, Optional

    from sentry_sdk._types import Log


def _without_lone_surrogates(value: str) -> str:
    """Replace lone surrogates with U+FFFD and keep valid surrogate pairs.

    json.dumps writes a lone surrogate as a hex escape. Relay rejects that
    escape and drops the whole log container, healthy logs included. Strings
    that are already valid UTF-8 are left untouched.
    """
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return value


def _clean_attribute_value(value: "Any") -> "Any":
    if isinstance(value, str):
        return _without_lone_surrogates(value)
    if isinstance(value, list):
        return [
            _without_lone_surrogates(item) if isinstance(item, str) else item
            for item in value
        ]
    return value


class LogBatcher(Batcher["Log"]):
    MAX_BEFORE_FLUSH = 100
    MAX_BEFORE_DROP = 1_000
    FLUSH_WAIT_TIME = 5.0

    TYPE = "log"
    CLIENT_REPORT_TYPE = "log_item"
    CONTENT_TYPE = "application/vnd.sentry.items.log+json"

    def __init__(
        self,
        capture_func: "Callable[[Envelope], None]",
        record_lost_func: "Callable[..., None]",
    ) -> None:
        super().__init__(capture_func, record_lost_func)
        self._queue: "deque[Log]" = deque()
        # Holds the claim of the one thread that gets to start the flusher.
        self._flusher_claim: "dict[int, object]" = {}

    def _reset_thread_state(self) -> None:
        super()._reset_thread_state()
        self._queue = deque()
        self._flusher_claim = {}

    def _ensure_thread(self) -> bool:
        """For forking processes we might need to restart this thread.
        This ensures that our process actually has that thread running.
        """
        if not self._running:
            return False

        pid = os.getpid()
        if self._flusher_pid == pid:
            return True

        # dict.setdefault is atomic, so exactly one thread gets to start the flusher.
        claim = object()
        if self._flusher_claim.setdefault(pid, claim) is not claim:
            return True

        self._flusher_pid = pid

        self._flusher = threading.Thread(target=self._flush_loop)
        self._flusher.daemon = True

        try:
            self._flusher.start()
        except RuntimeError:
            # Unfortunately at this point the interpreter is in a state that no
            # longer allows us to spawn a thread and we have to bail.
            self._running = False
            return False

        return True

    def add(self, item: "Log") -> None:
        # Bail out if the current thread is already executing batcher code.
        # This prevents deadlocks when code running inside the batcher (e.g.
        # _to_envelope_item during flush, or _flush_event.wait/set) triggers
        # a GC-emitted warning that routes back through the logging
        # integration into add().
        if getattr(self._active, "flag", False):
            return None

        self._active.flag = True
        try:
            if not self._ensure_thread():
                return None

            queue = self._queue
            if len(queue) >= self.MAX_BEFORE_DROP:
                self._record_lost(item)
                return None

            queue.append(item)
            if len(queue) < self.MAX_BEFORE_FLUSH or self._flush_event.is_set():
                return None

            self._flush_event.set()
        finally:
            self._active.flag = False

    def _flush(self) -> "Optional[Envelope]":
        queue = self._queue
        items: "list[Log]" = []
        # Only take what's queued now. Producers can keep enqueuing.
        # The flusher thread and an explicit flush() may consume concurrently,
        # so the queue can run dry before the loop ends.
        for _ in range(len(queue)):
            try:
                items.append(queue.popleft())
            except IndexError:
                break

        if not items:
            return None

        envelope = Envelope(
            headers={"sent_at": format_timestamp(datetime.now(timezone.utc))}
        )
        envelope.add_item(self._to_envelope_item(items))
        self._capture_func(envelope)
        return envelope

    @staticmethod
    def _to_transport_format(item: "Log") -> "Any":
        if ATTRIBUTE.SENTRY_SEVERITY_NUMBER not in item["attributes"]:
            item["attributes"][ATTRIBUTE.SENTRY_SEVERITY_NUMBER] = item[
                "severity_number"
            ]
        if ATTRIBUTE.SENTRY_SEVERITY_TEXT not in item["attributes"]:
            item["attributes"][ATTRIBUTE.SENTRY_SEVERITY_TEXT] = item["severity_text"]

        attributes = {}
        for key, value in item["attributes"].items():
            if isinstance(key, str):
                key = _without_lone_surrogates(key)
            serialized = serialize_attribute(value)
            serialized["value"] = _clean_attribute_value(serialized["value"])
            attributes[key] = serialized

        res = {
            "timestamp": int(item["time_unix_nano"]) / 1.0e9,
            "level": str(item["severity_text"]),
            "body": _without_lone_surrogates(str(item["body"])),
            "attributes": attributes,
        }

        if item.get("trace_id") is not None:
            res["trace_id"] = item["trace_id"]

        if item.get("span_id") is not None:
            res["span_id"] = item["span_id"]

        return res
