import time
from typing import TYPE_CHECKING, Any, Optional

import sentry_sdk
from sentry_sdk._lock_free_metrics_batcher import LockFreeMetricsBatcher
from sentry_sdk.traces import NoOpSpan
from sentry_sdk.utils import format_attribute

if TYPE_CHECKING:
    from sentry_sdk._types import Attributes, Metric, MetricType


def _capture_metric(
    name: str,
    metric_type: "MetricType",
    value: float,
    unit: "Optional[str]" = None,
    attributes: "Optional[Attributes]" = None,
) -> None:
    scope = sentry_sdk.get_current_scope()
    batcher = scope.get_client().metrics_batcher
    if isinstance(batcher, LockFreeMetricsBatcher):
        span = scope.span
        if not batcher.admit(
            name=name,
            with_sampled_span=span is not None and not isinstance(span, NoOpSpan),
        ):
            return

    attrs: "Attributes" = {}

    if attributes:
        for k, v in attributes.items():
            attrs[k] = format_attribute(v)

    metric: "Metric" = {
        "timestamp": time.time(),
        "trace_id": None,
        "span_id": None,
        "name": name,
        "type": metric_type,
        "value": float(value),
        "unit": unit,
        "attributes": attrs,
    }

    scope._capture_metric(metric)


def count(
    name: str,
    value: float,
    unit: "Optional[str]" = None,
    attributes: "Optional[dict[str, Any]]" = None,
) -> None:
    """
    Emit a counter metric.

    :param name: The metric name.
    :param value: The amount to increment the counter by.
    :param unit: The unit of the value, for example ``"millisecond"``.
    :param attributes: Attributes to attach to the metric.
    """
    _capture_metric(name, "counter", value, unit, attributes)


def gauge(
    name: str,
    value: float,
    unit: "Optional[str]" = None,
    attributes: "Optional[dict[str, Any]]" = None,
) -> None:
    """
    Emit a gauge metric.

    :param name: The metric name.
    :param value: The current value of the gauge.
    :param unit: The unit of the value, for example ``"millisecond"``.
    :param attributes: Attributes to attach to the metric.
    """
    _capture_metric(name, "gauge", value, unit, attributes)


def distribution(
    name: str,
    value: float,
    unit: "Optional[str]" = None,
    attributes: "Optional[dict[str, Any]]" = None,
) -> None:
    """
    Emit a distribution metric.

    :param name: The metric name.
    :param value: The observed value.
    :param unit: The unit of the value, for example ``"millisecond"``.
    :param attributes: Attributes to attach to the metric.
    """
    _capture_metric(name, "distribution", value, unit, attributes)
