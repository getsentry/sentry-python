import bisect
import itertools
import os
import random
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING, NamedTuple

from sentry_sdk._batcher import Batcher
from sentry_sdk.envelope import Envelope
from sentry_sdk.utils import (
    format_timestamp,
    serialize_attribute,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Optional

    from sentry_sdk._types import Metric

ONE_PER_WINDOW_TARGET_PER_SECOND = 0.4


def _water_fill(limit: int, seen: int, other_seen: int, with_sampled_span: bool) -> int:
    half = (limit + 1) // 2 if with_sampled_span else limit // 2
    return min(seen, max(half, limit - other_seen))


class _ReservoirKey(NamedTuple):
    name: str
    with_sampled_span: bool


class _Reservoir:
    __slots__ = ("kept", "seen", "index")

    def __init__(self) -> None:
        self.kept: "list[Metric]" = []
        self.seen = 0
        # The slot admit picked for the metric currently on its way to add.
        self.index: "Optional[int]" = None


class _ThreadState:
    """The metrics collected by one thread in a given window."""

    __slots__ = ("reservoirs",)

    def __init__(self) -> None:
        self.reservoirs: "defaultdict[_ReservoirKey, _Reservoir]" = defaultdict(
            _Reservoir
        )


class _Window:
    """
    One time window in which multiple threads concurrently capture metrics.
    Only the thread with the given identifier should change its local state.
    """

    __slots__ = (
        "limits",
        "default_limit",
        "start",
        "threads",
        "retire_claims",
        "number_kept",
        "trace_connected_number_kept",
        "drop_metric",
    )

    def __init__(
        self, limits: "dict[str, int]", default_limit: "Optional[int]"
    ) -> None:
        self.limits = limits
        self.default_limit = default_limit
        self.start = time.monotonic()
        self.threads: "defaultdict[int, _ThreadState]" = defaultdict(_ThreadState)
        self.retire_claims: "list[object]" = []
        self.number_kept = 0
        self.trace_connected_number_kept = 0
        self.drop_metric: "dict[str, bool]" = {}


class _Admitted(threading.local):
    window: "Optional[_Window]" = None
    with_sampled_span = False


class LockFreeMetricsBatcher(Batcher["Metric"]):
    MAX_UNSAMPLED_BEFORE_FLUSH = 1000
    MAX_UNSAMPLED_BEFORE_DROP = 5_000
    MAX_KEPT_PER_WINDOW = 5_000
    FLUSH_WAIT_TIME = 5.0

    TYPE = "trace_metric"
    CLIENT_REPORT_TYPE = "trace_metric"
    CONTENT_TYPE = "application/vnd.sentry.items.trace-metric+json"

    def __init__(
        self,
        capture_func: "Callable[[Envelope], None]",
        record_lost_func: "Callable[..., None]",
        rates: "dict[str, float]",
        default_rate: "Optional[float]",
    ) -> None:
        super().__init__(capture_func, record_lost_func)

        self._limits = {
            name: int(
                max(rate, ONE_PER_WINDOW_TARGET_PER_SECOND) * self.FLUSH_WAIT_TIME
            )
            for name, rate in rates.items()
        }
        self._window_rates = {
            name: min(rate / ONE_PER_WINDOW_TARGET_PER_SECOND, 1.0)
            for name, rate in rates.items()
        }

        self._default_limit: "Optional[int]" = None
        self._default_window_rate = 1.0
        if default_rate is not None:
            self._default_limit = int(
                max(default_rate, ONE_PER_WINDOW_TARGET_PER_SECOND)
                * self.FLUSH_WAIT_TIME
            )
            self._default_window_rate = min(
                default_rate / ONE_PER_WINDOW_TARGET_PER_SECOND, 1.0
            )

        self._queue: "deque[Metric]" = deque()
        self._window = _Window(self._limits, self._default_limit)
        self._admitted = _Admitted()
        self._retired: "deque[_Window]" = deque(maxlen=20)
        # Holds the claim of the one thread that gets to start the flusher.
        self._flusher_claim: "dict[str, object]" = {}

    def _reset_thread_state(self) -> None:
        super()._reset_thread_state()
        self._queue = deque()
        self._window = _Window(self._limits, self._default_limit)
        self._admitted = _Admitted()
        self._retired = deque(maxlen=20)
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
        if self._flusher_claim.setdefault("flusher", claim) is not claim:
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

    def add(self, item: "Metric") -> None:
        # Bail out if the current thread is already executing batcher code.
        if getattr(self._active, "flag", False):
            return None

        self._active.flag = True
        try:
            if not self._ensure_thread():
                return None

            if self._limits.get(item["name"], self._default_limit) is None:
                if len(self._queue) >= self.MAX_UNSAMPLED_BEFORE_DROP:
                    self._record_lost(item)
                    return None

                self._queue.append(item)
                if (
                    len(self._queue) < self.MAX_UNSAMPLED_BEFORE_FLUSH
                    or self._flush_event.is_set()
                ):
                    return

                self._flush_event.set()
                return

            window = self._admitted.window
            if window is None:
                return

            limit = window.limits.get(item["name"], window.default_limit)
            if limit is None:
                return

            reservoir = window.threads[threading.get_ident()].reservoirs[
                _ReservoirKey(item["name"], self._admitted.with_sampled_span)
            ]
            if reservoir.index is not None and reservoir.index < len(reservoir.kept):
                reservoir.kept[reservoir.index] = item
            else:
                # Make room by evicting from the other side, which admit only
                # lets us do while that side keeps more than its share.
                other = window.threads[threading.get_ident()].reservoirs.get(
                    _ReservoirKey(item["name"], not self._admitted.with_sampled_span)
                )
                if (
                    other is not None
                    and other.kept
                    and len(reservoir.kept) + len(other.kept) >= limit
                ):
                    other.kept.pop(random.randrange(len(other.kept)))
                if self._admitted.with_sampled_span:
                    window.trace_connected_number_kept += 1
                else:
                    window.number_kept += 1
                reservoir.kept.append(item)
            reservoir.index = None

            if time.monotonic() - window.start >= self.FLUSH_WAIT_TIME:
                self._retire_window(window)
        finally:
            self._active.flag = False

    def admit(self, name: str, with_sampled_span: bool = False) -> bool:
        """
        Count a captured metric and decide whether window sampling keeps it.
        """
        window = self._window
        limit = window.limits.get(name, window.default_limit)
        if limit is None:
            return True

        self._admitted.window = window
        self._admitted.with_sampled_span = with_sampled_span
        reservoir = window.threads[threading.get_ident()].reservoirs[
            _ReservoirKey(name, with_sampled_span)
        ]
        reservoir.seen += 1
        reservoir.index = None

        window_rate = self._window_rates.get(name, self._default_window_rate)
        # dict.setdefault is atomic, so all threads agree on the decision.
        if window_rate < 1.0 and window.drop_metric.setdefault(
            name, random.random() >= window_rate
        ):
            # Dropped metrics never reach add, so start the flusher here to
            # ensure windows are rotated.
            self._ensure_thread()
            return False

        other = window.threads[threading.get_ident()].reservoirs.get(
            _ReservoirKey(name, not with_sampled_span)
        )
        if len(reservoir.kept) < _water_fill(
            limit,
            reservoir.seen,
            0 if other is None else other.seen,
            with_sampled_span,
        ) and (
            not reservoir.kept
            or (
                window.trace_connected_number_kept
                if with_sampled_span
                else window.number_kept
            )
            < self.MAX_KEPT_PER_WINDOW
        ):
            return True

        index = random.randrange(reservoir.seen)
        if index >= len(reservoir.kept):
            return False

        reservoir.index = index
        return True

    def _retire_window(self, window: "_Window") -> None:
        claim = object()
        window.retire_claims.append(claim)
        if window.retire_claims[0] is not claim:
            return

        self._window = _Window(self._limits, self._default_limit)
        self._retired.append(window)

    def flush(self) -> None:
        self._retire_window(self._window)
        super().flush()

    def _flush(self) -> None:
        queue = self._queue
        items: "list[Metric]" = []
        # Only take what's queued now. Producers can keep enqueuing (no locks).
        for _ in range(len(queue)):
            try:
                items.append(queue.popleft())
            except IndexError:
                break

        self._send(items)

        sampled_out = 0

        now = time.monotonic()
        window = self._window
        if now - window.start >= self.FLUSH_WAIT_TIME:
            self._retire_window(window)

        for window in self._retired.copy():
            if (
                threading.current_thread() is self._flusher
                and now - window.start < self.FLUSH_WAIT_TIME + 0.05
            ):
                break
            try:
                window = self._retired.popleft()
            except IndexError:
                break

            window_items: "list[Metric]" = []
            sampled_out += self._harvest(window, window_items)
            self._send(window_items)

        if sampled_out:
            self._record_lost_func(
                reason="sample_rate",
                data_category=self.CLIENT_REPORT_TYPE,
                quantity=sampled_out,
            )

    def _send(self, items: "list[Metric]") -> None:
        if not items:
            return

        envelope = Envelope(
            headers={"sent_at": format_timestamp(datetime.now(timezone.utc))}
        )
        envelope.add_item(self._to_envelope_item(items))
        self._capture_func(envelope)

    def _harvest(self, window: "_Window", items: "list[Metric]") -> int:
        by_key: "dict[_ReservoirKey, list[_Reservoir]]" = {}
        for state in window.threads.copy().values():
            for key, reservoir in state.reservoirs.copy().items():
                by_key.setdefault(key, []).append(reservoir)
        window.threads.clear()

        number_seen = {
            key: sum(reservoir.seen for reservoir in reservoirs)
            for key, reservoirs in by_key.items()
        }

        sampled_out = 0
        for key, reservoirs in by_key.items():
            limit = window.limits.get(key.name, window.default_limit)
            if limit is None:
                continue

            limit = _water_fill(
                limit,
                number_seen[key],
                number_seen.get(_ReservoirKey(key.name, not key.with_sampled_span), 0),
                key.with_sampled_span,
            )

            bounds = list(
                itertools.accumulate(reservoir.seen for reservoir in reservoirs)
            )
            slots = [0] * len(reservoirs)
            for position in random.sample(range(bounds[-1]), min(limit, bounds[-1])):
                slots[bisect.bisect_right(bounds, position)] += 1

            kept: "list[Metric]" = []
            for reservoir, count in zip(reservoirs, slots):
                thread_kept = reservoir.kept.copy()
                kept.extend(random.sample(thread_kept, min(count, len(thread_kept))))
            if not kept:
                sampled_out += bounds[-1]
                continue

            items.extend(kept)
            rate = (
                len(kept)
                / bounds[-1]
                * self._window_rates.get(key.name, self._default_window_rate)
            )
            for item in kept:
                user_rate = item["attributes"].get("sentry.client_sample_rate")
                if isinstance(user_rate, (int, float)) and not isinstance(
                    user_rate, bool
                ):
                    item["attributes"]["sentry.client_sample_rate"] = rate * user_rate
                    continue

                item["attributes"]["sentry.client_sample_rate"] = rate
            sampled_out += bounds[-1] - len(kept)

        return sampled_out

    @staticmethod
    def _to_transport_format(item: "Metric") -> "Any":
        res = {
            "timestamp": item["timestamp"],
            "name": item["name"],
            "type": item["type"],
            "value": item["value"],
            "attributes": {
                k: serialize_attribute(v) for (k, v) in item["attributes"].items()
            },
        }

        if item.get("trace_id") is not None:
            res["trace_id"] = item["trace_id"]

        if item.get("span_id") is not None:
            res["span_id"] = item["span_id"]

        if item.get("unit") is not None:
            res["unit"] = item["unit"]

        return res
