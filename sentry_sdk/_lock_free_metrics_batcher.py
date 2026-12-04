import bisect
import itertools
import math
import os
import random
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sentry_sdk._batcher import Batcher
from sentry_sdk.envelope import Envelope
from sentry_sdk.utils import (
    format_timestamp,
    serialize_attribute,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Optional

    from sentry_sdk._types import Metric


class _Reservoir:
    __slots__ = ("kept", "seen", "index")

    def __init__(self) -> None:
        self.kept: "list[Metric]" = []
        self.seen = 0
        # The slot admit picked for the metric currently on its way to add.
        self.index: "Optional[int]" = None


class _ThreadState:
    """
    The metrics collected by one thread in a given window, keyed by metric name
    and whether the metric was captured on a sampled span.
    """

    __slots__ = ("reservoirs",)

    def __init__(self) -> None:
        self.reservoirs: "defaultdict[tuple[str, bool], _Reservoir]" = defaultdict(
            _Reservoir
        )


class _Window:
    """
    One time window in which multiple threads concurrently capture metrics.
    Only the thread with the given identifier should change its local state.

    Limits are the expected number of metrics to keep per name in the window
    and can be fractional. Metrics with and without a sampled span share one
    limit: each side gets half, and a side that has fewer metrics than its
    half gives the rest to the other side.
    """

    __slots__ = (
        "limits",
        "default_limit",
        "start",
        "threads",
        "retire_claims",
        "number_kept",
    )

    def __init__(
        self, limits: "dict[str, float]", default_limit: "Optional[float]"
    ) -> None:
        self.limits = limits
        self.default_limit = default_limit
        self.start = time.monotonic()
        self.threads: "defaultdict[int, _ThreadState]" = defaultdict(_ThreadState)
        self.retire_claims: "list[object]" = []
        # Indexed by with_sampled_span, so each side has its own cap.
        self.number_kept = [0, 0]


class _Admitted(threading.local):
    window: "Optional[_Window]" = None
    with_sampled_span = False


def _slot_outcomes(
    limit: float, seen: "list[int]"
) -> "list[tuple[float, tuple[int, int]]]":
    """
    Every way a window can split its slots for one name, with its probability.

    A fractional limit rounds up with a probability equal to its fraction, so
    the window keeps `limit` metrics on average. Each side gets half the slots.
    An odd slot goes to either side with equal probability. A side with fewer
    metrics than its slots gives the rest to the other side.
    """
    base = math.floor(limit)
    fraction = limit - base
    outcomes: "list[tuple[float, tuple[int, int]]]" = []
    for total, weight in ((base, 1 - fraction), (base + 1, fraction)):
        if weight <= 0:
            continue
        odd_sides = (0, 1) if total % 2 else (0,)
        for odd_side in odd_sides:
            slots = [total // 2, total // 2]
            if total % 2:
                slots[odd_side] += 1
            for side in (0, 1):
                spare = slots[side] - seen[side]
                if spare > 0:
                    slots[side] = seen[side]
                    slots[1 - side] += spare
            outcomes.append((weight / len(odd_sides), (slots[0], slots[1])))
    return outcomes


def _sample_reservoirs(reservoirs: "list[_Reservoir]", limit: int) -> "list[Metric]":
    """
    Pick `limit` metrics across the threads' reservoirs, giving each thread
    slots in proportion to how many metrics it saw.
    """
    bounds = list(itertools.accumulate(reservoir.seen for reservoir in reservoirs))
    slots = [0] * len(reservoirs)
    for position in random.sample(range(bounds[-1]), min(limit, bounds[-1])):
        slots[bisect.bisect_right(bounds, position)] += 1

    kept: "list[Metric]" = []
    for reservoir, count in zip(reservoirs, slots):
        thread_kept = reservoir.kept.copy()
        kept.extend(random.sample(thread_kept, min(count, len(thread_kept))))
    return kept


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

        # Rounded so that rates like 0.6/s give exactly 3, not 3.0000000000000004.
        self._limits = {
            name: round(rate * self.FLUSH_WAIT_TIME, 9) for name, rate in rates.items()
        }
        self._default_limit: "Optional[float]" = None
        if default_rate is not None:
            self._default_limit = round(default_rate * self.FLUSH_WAIT_TIME, 9)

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

            with_sampled_span = self._admitted.with_sampled_span
            reservoir = window.threads[threading.get_ident()].reservoirs[
                (item["name"], with_sampled_span)
            ]
            # Past the cap, still keep the first metric of each name per thread.
            if len(reservoir.kept) < math.ceil(limit) and (
                not reservoir.kept
                or window.number_kept[with_sampled_span] < self.MAX_KEPT_PER_WINDOW
            ):
                window.number_kept[with_sampled_span] += 1
                reservoir.kept.append(item)
            elif reservoir.index is not None:
                reservoir.kept[reservoir.index] = item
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
            (name, with_sampled_span)
        ]
        reservoir.seen += 1
        # Each side may get the whole limit when the other side is empty, so
        # keep up to the largest number of slots the window can hand out.
        if len(reservoir.kept) < math.ceil(limit) and (
            not reservoir.kept
            or window.number_kept[with_sampled_span] < self.MAX_KEPT_PER_WINDOW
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
        by_name: "dict[str, tuple[list[_Reservoir], list[_Reservoir]]]" = {}
        for state in window.threads.copy().values():
            for (name, with_sampled_span), reservoir in state.reservoirs.copy().items():
                by_name.setdefault(name, ([], []))[with_sampled_span].append(reservoir)
        window.threads.clear()

        sampled_out = 0
        for name, sides in by_name.items():
            limit = window.limits.get(name, window.default_limit)
            if limit is None:
                continue

            seen = [sum(reservoir.seen for reservoir in side) for side in sides]
            outcomes = _slot_outcomes(limit, seen)
            (_, slots_by_side) = random.choices(
                outcomes, weights=[weight for weight, _ in outcomes]
            )[0]

            for with_sampled_span, reservoirs in enumerate(sides):
                total = seen[with_sampled_span]
                if not total:
                    continue

                target = min(slots_by_side[with_sampled_span], total)
                kept = _sample_reservoirs(reservoirs, target)
                if not kept:
                    sampled_out += total
                    continue

                # The chance that a given metric is kept, over every way the
                # window could have split its slots. Scaled down when the
                # reservoirs held fewer metrics than the side's slots.
                expected = sum(
                    weight * min(slots[with_sampled_span], total)
                    for weight, slots in outcomes
                )
                rate = expected / total
                if len(kept) < target:
                    rate *= len(kept) / target

                items.extend(kept)
                for item in kept:
                    user_rate = item["attributes"].get("sentry.client_sample_rate")
                    if isinstance(user_rate, (int, float)) and not isinstance(
                        user_rate, bool
                    ):
                        item["attributes"]["sentry.client_sample_rate"] = (
                            rate * user_rate
                        )
                        continue

                    item["attributes"]["sentry.client_sample_rate"] = rate
                sampled_out += total - len(kept)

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
