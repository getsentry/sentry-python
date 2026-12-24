import os
import sys
from unittest import mock

import pytest
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk import get_client
from sentry_sdk.consts import VERSION


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_basics(sentry_init, window_sampling, capture_items):
    sentry_init(_experiments={"metrics_target_per_second": window_sampling})
    items = capture_items("trace_metric")

    sentry_sdk.metrics.count("test.counter", 1)
    sentry_sdk.metrics.gauge("test.gauge", 42, unit="millisecond")
    sentry_sdk.metrics.distribution("test.distribution", 200, unit="second")

    get_client().flush()
    metrics = [item.payload for item in items]

    assert len(metrics) == 3

    assert metrics[0]["name"] == "test.counter"
    assert metrics[0]["type"] == "counter"
    assert metrics[0]["value"] == 1.0
    assert "unit" not in metrics[0]
    assert ATTRIBUTE.SENTRY_SDK_NAME in metrics[0]["attributes"]
    assert ATTRIBUTE.SENTRY_SDK_VERSION in metrics[0]["attributes"]

    assert metrics[1]["name"] == "test.gauge"
    assert metrics[1]["type"] == "gauge"
    assert metrics[1]["value"] == 42.0
    assert metrics[1]["unit"] == "millisecond"

    assert metrics[2]["name"] == "test.distribution"
    assert metrics[2]["type"] == "distribution"
    assert metrics[2]["value"] == 200.0
    assert metrics[2]["unit"] == "second"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_with_attributes(sentry_init, window_sampling, capture_items):
    sentry_init(
        release="1.0.0",
        environment="test",
        server_name="test-server",
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    sentry_sdk.metrics.count(
        "test.counter", 1, attributes={"endpoint": "/api/test", "status": "success"}
    )

    get_client().flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1

    assert metrics[0]["attributes"]["endpoint"] == "/api/test"
    assert metrics[0]["attributes"]["status"] == "success"
    assert metrics[0]["attributes"][ATTRIBUTE.SENTRY_RELEASE] == "1.0.0"
    assert metrics[0]["attributes"][ATTRIBUTE.SENTRY_ENVIRONMENT] == "test"

    assert metrics[0]["attributes"][ATTRIBUTE.SERVER_ADDRESS] == "test-server"
    assert metrics[0]["attributes"][ATTRIBUTE.SENTRY_SDK_NAME].startswith(
        "sentry.python"
    )
    assert metrics[0]["attributes"][ATTRIBUTE.SENTRY_SDK_VERSION] == VERSION


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_with_user(sentry_init, window_sampling, capture_items):
    sentry_init(
        data_collection={"user_info": True},
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    sentry_sdk.set_user(
        {"id": "user-123", "email": "test@example.com", "username": "testuser"}
    )
    sentry_sdk.metrics.count("test.user.counter", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1

    assert metrics[0]["attributes"][ATTRIBUTE.USER_ID] == "user-123"
    assert metrics[0]["attributes"][ATTRIBUTE.USER_EMAIL] == "test@example.com"
    assert metrics[0]["attributes"][ATTRIBUTE.USER_NAME] == "testuser"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_no_user_if_user_info_off(sentry_init, window_sampling, capture_items):
    sentry_init(
        data_collection={"user_info": False},
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    sentry_sdk.set_user(
        {"id": "user-123", "email": "test@example.com", "username": "testuser"}
    )
    sentry_sdk.metrics.count("test.user.counter", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1

    assert ATTRIBUTE.USER_ID not in metrics[0]["attributes"]
    assert ATTRIBUTE.USER_EMAIL not in metrics[0]["attributes"]
    assert ATTRIBUTE.USER_NAME not in metrics[0]["attributes"]


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_with_span(sentry_init, window_sampling, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    with sentry_sdk.start_span(name="test-span") as segment:
        sentry_sdk.metrics.count("test.span.counter", 1)

    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1

    assert metrics[0]["trace_id"] is not None
    assert metrics[0]["trace_id"] == segment.trace_id
    assert metrics[0]["span_id"] == segment.span_id


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_tracing_without_performance(
    sentry_init, window_sampling, capture_items
):
    sentry_init(_experiments={"metrics_target_per_second": window_sampling})
    items = capture_items("trace_metric")

    with sentry_sdk.isolation_scope() as isolation_scope:
        sentry_sdk.metrics.count("test.span.counter", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1

    propagation_context = isolation_scope._propagation_context
    assert propagation_context is not None
    assert metrics[0]["trace_id"] == propagation_context.trace_id
    # Per the metrics spec, span_id is only attached when a span is
    # active when the metric is emitted. The propagation context's
    # synthesized span_id must not be used as a fallback.
    assert "span_id" not in metrics[0]


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_before_send(sentry_init, window_sampling, capture_items):
    before_metric_called = False

    def _before_metric(record, hint):
        nonlocal before_metric_called

        assert set(record.keys()) == {
            "timestamp",
            "trace_id",
            "span_id",
            "name",
            "type",
            "value",
            "unit",
            "attributes",
        }

        if record["name"] == "test.skip":
            return None

        before_metric_called = True
        return record

    sentry_init(
        before_send_metric=_before_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    sentry_sdk.metrics.count("test.skip", 1)
    sentry_sdk.metrics.count("test.keep", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    assert len(metrics) == 1
    assert metrics[0]["name"] == "test.keep"
    assert before_metric_called


@pytest.mark.tests_internal_exceptions
@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_before_send_raises_does_not_crash_application(
    sentry_init, window_sampling, capture_items
):
    def _before_metric(record, hint):
        raise ValueError("before_send_metric error")

    sentry_init(
        before_send_metric=_before_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")

    sentry_sdk.metrics.count("test.keep", 1)

    get_client().flush()

    # The exception in before_send_metric is swallowed and the metric is
    # dropped.
    metrics = [item.payload for item in items]
    assert not metrics


@pytest.mark.tests_internal_exceptions
@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_before_send_raises_records_callback_error(
    sentry_init, window_sampling, capture_items, capture_record_lost_event_calls
):
    def _before_metric(record, hint):
        raise ValueError("before_send_metric error")

    sentry_init(
        before_send_metric=_before_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")
    record_lost_event_calls = capture_record_lost_event_calls()

    sentry_sdk.metrics.count("test.keep", 1)

    get_client().flush()

    assert not items
    (lost_event_call,) = [
        call for call in record_lost_event_calls if call[0] == "callback_error"
    ]
    reason, data_category, item, quantity = lost_event_call
    assert data_category == "trace_metric"
    assert quantity == 1
    assert item.type == "trace_metric"
    assert item.headers["item_count"] == 1
    assert item.payload.json["items"][0]["name"] == "test.keep"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metrics_before_send_returns_none_records_before_send(
    sentry_init, window_sampling, capture_items, capture_record_lost_event_calls
):
    def _before_metric(record, hint):
        return None

    sentry_init(
        before_send_metric=_before_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )
    items = capture_items("trace_metric")
    record_lost_event_calls = capture_record_lost_event_calls()

    sentry_sdk.metrics.count("test.drop", 1)

    get_client().flush()

    assert not items
    (lost_event_call,) = [
        call for call in record_lost_event_calls if call[0] == "before_send"
    ]
    reason, data_category, item, quantity = lost_event_call
    assert data_category == "trace_metric"
    assert quantity == 1
    assert item.type == "trace_metric"
    assert item.headers["item_count"] == 1
    assert item.payload.json["items"][0]["name"] == "test.drop"


@pytest.mark.parametrize("traces_sample_rate", [0.0, 1.0])
def test_metrics_before_send_unsupported_edit(
    sentry_init, traces_sample_rate, capture_items
):
    def _before_metric(record, hint):
        record["name"] = "test.renamed"
        return record

    sentry_init(
        traces_sample_rate=traces_sample_rate,
        before_send_metric=_before_metric,
        _experiments={"metrics_target_per_second": {"test.original": 2}},
    )
    items = capture_items("trace_metric")

    with sentry_sdk.start_span(name="test-span"):
        sentry_sdk.metrics.count("test.original", 1)

    get_client().flush()

    metrics = [item.payload for item in items]

    assert len(metrics) == 1
    (metric,) = metrics

    assert metric["name"] == "test.original"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_transport_format(sentry_init, window_sampling, capture_envelopes):
    sentry_init(
        server_name="test-server",
        release="1.0.0",
        _experiments={"metrics_target_per_second": window_sampling},
    )

    envelopes = capture_envelopes()

    sentry_sdk.metrics.count("test.counter", 1)

    sentry_sdk.flush()

    assert len(envelopes) == 1
    assert len(envelopes[0].items) == 1
    item = envelopes[0].items[0]

    assert item.type == "trace_metric"
    assert item.headers == {
        "type": "trace_metric",
        "item_count": 1,
        "content_type": "application/vnd.sentry.items.trace-metric+json",
    }
    assert item.payload.json == {
        "version": 2,
        "items": [
            {
                "name": "test.counter",
                "type": "counter",
                "value": 1,
                "timestamp": mock.ANY,
                "trace_id": mock.ANY,
                "attributes": {
                    ATTRIBUTE.SENTRY_ENVIRONMENT: {
                        "type": "string",
                        "value": "production",
                    },
                    ATTRIBUTE.SENTRY_RELEASE: {
                        "type": "string",
                        "value": "1.0.0",
                    },
                    ATTRIBUTE.PROCESS_RUNTIME_NAME: {
                        "type": "string",
                        "value": mock.ANY,
                    },
                    ATTRIBUTE.PROCESS_RUNTIME_VERSION: {
                        "type": "string",
                        "value": mock.ANY,
                    },
                    ATTRIBUTE.SENTRY_SDK_NAME: {
                        "type": "string",
                        "value": mock.ANY,
                    },
                    ATTRIBUTE.SENTRY_SDK_VERSION: {
                        "type": "string",
                        "value": VERSION,
                    },
                    ATTRIBUTE.SERVER_ADDRESS: {
                        "type": "string",
                        "value": "test-server",
                    },
                },
            }
        ],
    }


def test_batcher_drops_metrics(sentry_init, monkeypatch):
    sentry_init()
    client = sentry_sdk.get_client()

    def no_op_flush(*args, **kwargs):
        pass

    monkeypatch.setattr(client.metrics_batcher, "_flush", no_op_flush)

    lost_event_calls = []

    def record_lost_event(reason, data_category=None, item=None, *, quantity=1):
        lost_event_calls.append((reason, data_category, item, quantity))

    monkeypatch.setattr(client.metrics_batcher, "_record_lost_func", record_lost_event)

    for i in range(10_005):  # 5 metrics over the hard limit
        sentry_sdk.metrics.count("test.counter", 1)

    assert len(lost_event_calls) == 5
    for lost_event_call in lost_event_calls:
        reason, data_category, item, quantity = lost_event_call

        assert reason == "queue_overflow"
        assert data_category == "trace_metric"
        assert quantity == 1

        assert item.type == "trace_metric"
        assert item.headers == {
            "type": "trace_metric",
            "item_count": 1,
            "content_type": "application/vnd.sentry.items.trace-metric+json",
        }
        assert item.payload.json["items"][0]["name"] == "test.counter"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metric_gets_attributes_from_scopes(
    sentry_init, window_sampling, capture_items
):
    sentry_init(_experiments={"metrics_target_per_second": window_sampling})

    items = capture_items("trace_metric")

    global_scope = sentry_sdk.get_global_scope()
    global_scope.set_attribute("global.attribute", "value")

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("current.attribute", "value")
        sentry_sdk.metrics.count("test", 1)

    sentry_sdk.metrics.count("test", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    (metric1, metric2) = metrics

    assert metric1["attributes"]["global.attribute"] == "value"
    assert metric1["attributes"]["current.attribute"] == "value"

    assert metric2["attributes"]["global.attribute"] == "value"
    assert "current.attribute" not in metric2["attributes"]


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_metric_attributes_override_scope_attributes(
    sentry_init, window_sampling, capture_items
):
    sentry_init(_experiments={"metrics_target_per_second": window_sampling})

    items = capture_items("trace_metric")

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("durable.attribute", "value1")
        scope.set_attribute("temp.attribute", "value1")
        sentry_sdk.metrics.count("test", 1, attributes={"temp.attribute": "value2"})

    get_client().flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert metric["attributes"]["durable.attribute"] == "value1"
    assert metric["attributes"]["temp.attribute"] == "value2"


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_log_array_attributes(sentry_init, window_sampling, capture_envelopes):
    """Test homogeneous list and tuple attributes, and fallback for inhomogeneous collections."""

    sentry_init(_experiments={"metrics_target_per_second": window_sampling})

    envelopes = capture_envelopes()

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("string_list.attribute", ["value1", "value2"])
        scope.set_attribute("int_tuple.attribute", (3, 2, 1, 4))
        scope.set_attribute("inhomogeneous_tuple.attribute", (3, 2.0, 1, 4))  # type: ignore[arg-type]

        sentry_sdk.metrics.count(
            "test",
            1,
            attributes={
                "float_list.attribute": [3.0, 3.5, 4.2],
                "bool_tuple.attribute": (False, False, True),
                "inhomogeneous_list.attribute": [3.2, True, None],
            },
        )

    get_client().flush()

    assert len(envelopes) == 1
    assert len(envelopes[0].items) == 1
    item = envelopes[0].items[0]
    serialized_attributes = item.payload.json["items"][0]["attributes"]

    assert serialized_attributes["string_list.attribute"] == {
        "value": ["value1", "value2"],
        "type": "array",
    }
    assert serialized_attributes["int_tuple.attribute"] == {
        "value": [3, 2, 1, 4],
        "type": "array",
    }
    assert serialized_attributes["inhomogeneous_tuple.attribute"] == {
        "value": "(3, 2.0, 1, 4)",
        "type": "string",
    }

    assert serialized_attributes["float_list.attribute"] == {
        "value": [3.0, 3.5, 4.2],
        "type": "array",
    }
    assert serialized_attributes["bool_tuple.attribute"] == {
        "value": [False, False, True],
        "type": "array",
    }
    assert serialized_attributes["inhomogeneous_list.attribute"] == {
        "value": "[3.2, True, None]",
        "type": "string",
    }


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_attributes_preserialized_in_before_send(
    sentry_init, window_sampling, capture_items
):
    """We don't surface user-held references to objects in attributes."""

    def before_send_metric(metric, _):
        assert isinstance(metric["attributes"]["instance"], str)
        assert isinstance(metric["attributes"]["dictionary"], str)
        assert isinstance(metric["attributes"]["inhomogeneous_list"], str)
        assert isinstance(metric["attributes"]["inhomogeneous_tuple"], str)

        return metric

    sentry_init(
        before_send_metric=before_send_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )

    items = capture_items("trace_metric")

    class Cat:
        pass

    instance = Cat()
    dictionary = {"color": "tortoiseshell"}

    sentry_sdk.metrics.count(
        "test.counter",
        1,
        attributes={
            "instance": instance,
            "dictionary": dictionary,
            "inhomogeneous_list": [3.2, True, None],
            "inhomogeneous_tuple": (3, 2.0, 1, 4),
        },
    )

    get_client().flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert isinstance(metric["attributes"]["instance"], str)
    assert isinstance(metric["attributes"]["dictionary"], str)


@pytest.mark.parametrize("window_sampling", [None, {"test.sampled": 2}])
def test_array_attributes_deep_copied_in_before_send(sentry_init, window_sampling):
    """We don't surface user-held references to objects in attributes."""

    strings = ["value1", "value2"]
    ints = (3, 2, 1, 4)

    def before_send_metric(metric, _):
        assert metric["attributes"]["string_list"] is not strings
        assert metric["attributes"]["int_tuple"] is not ints

        return metric

    sentry_init(
        before_send_metric=before_send_metric,
        _experiments={"metrics_target_per_second": window_sampling},
    )

    sentry_sdk.metrics.count(
        "test.counter",
        1,
        attributes={
            "string_list": strings,
            "int_tuple": ints,
        },
    )

    get_client().flush()


@pytest.mark.parametrize("traces_sample_rate", [0.0, 1.0])
def test_metrics_window_sampling(
    sentry_init, traces_sample_rate, capture_items, capture_record_lost_event_calls
):
    sentry_init(
        traces_sample_rate=traces_sample_rate,
        _experiments={"metrics_target_per_second": {"test.hot": 1.5, "test.cold": 2}},
    )
    items = capture_items("trace_metric")
    record_lost_event_calls = capture_record_lost_event_calls()

    with sentry_sdk.start_span(name="test-span"):
        for _ in range(200):
            sentry_sdk.metrics.count(
                "test.hot", 1, attributes={"sentry.client_sample_rate": 0.5}
            )
        for _ in range(3):
            sentry_sdk.metrics.count("test.cold", 1)

    get_client().flush()

    metrics = [item.payload for item in items]

    hot = [metric for metric in metrics if metric["name"] == "test.hot"]
    kept = 7
    assert len(hot) == kept
    for metric in hot:
        assert metric["attributes"]["sentry.client_sample_rate"] == kept / 200 * 0.5

    cold = [metric for metric in metrics if metric["name"] == "test.cold"]
    assert len(cold) == 3

    assert [call for call in record_lost_event_calls if call[1] == "trace_metric"] == [
        ("sample_rate", "trace_metric", None, 200 - kept),
    ]


@pytest.mark.parametrize("traces_sample_rate", [0.0, 1.0])
def test_metrics_window_sampling_all_names(
    sentry_init, traces_sample_rate, capture_items
):
    sentry_init(
        traces_sample_rate=traces_sample_rate,
        _experiments={"metrics_default_target_per_second": 0.4},
    )
    items = capture_items("trace_metric")

    for name in ("test.a", "test.b"):
        for _ in range(50):
            sentry_sdk.metrics.count(name, 1)
        with sentry_sdk.start_span(name="test-span"):
            for _ in range(50):
                sentry_sdk.metrics.count(name, 1)

    get_client().flush()

    for name in ("test.a", "test.b"):
        metrics = [item.payload for item in items if item.payload["name"] == name]
        if traces_sample_rate:
            assert sorted("span_id" in metric for metric in metrics) == [False, True]
            rate = 1 / 50
        else:
            assert len(metrics) == 2
            rate = 2 / 100
        for metric in metrics:
            assert metric["attributes"]["sentry.client_sample_rate"] == rate


@pytest.mark.parametrize("traces_sample_rate", [0.0, 1.0])
def test_metrics_window_sampling_new_window(
    sentry_init, traces_sample_rate, capture_items
):
    sentry_init(
        traces_sample_rate=traces_sample_rate,
        _experiments={"metrics_target_per_second": {"test.counter": 2}},
    )
    items = capture_items("trace_metric")

    for count in (30, 50):
        with sentry_sdk.start_span(name="test-span"):
            for _ in range(count):
                sentry_sdk.metrics.count("test.counter", 1)
        get_client().flush()

        metrics = [item.payload for item in items]
        assert len(metrics) == 10
        for metric in metrics:
            assert metric["attributes"]["sentry.client_sample_rate"] == 10 / count

        items.clear()


@pytest.mark.parametrize(
    "without_span, with_span, kept_without_span, kept_with_span",
    [(100, 2, 8, 2), (2, 100, 2, 8), (100, 100, 5, 5)],
)
def test_metrics_window_sampling_water_filling(
    sentry_init,
    capture_items,
    without_span,
    with_span,
    kept_without_span,
    kept_with_span,
):
    sentry_init(
        traces_sample_rate=1.0,
        _experiments={"metrics_target_per_second": {"test.counter": 2}},
    )
    items = capture_items("trace_metric")

    for _ in range(without_span):
        sentry_sdk.metrics.count("test.counter", 1)
    with sentry_sdk.start_span(name="test-span"):
        for _ in range(with_span):
            sentry_sdk.metrics.count("test.counter", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    metrics_without_span = [metric for metric in metrics if "span_id" not in metric]
    assert len(metrics_without_span) == kept_without_span
    for metric in metrics_without_span:
        assert (
            metric["attributes"]["sentry.client_sample_rate"]
            == kept_without_span / without_span
        )

    metrics_with_span = [metric for metric in metrics if "span_id" in metric]
    assert len(metrics_with_span) == kept_with_span
    for metric in metrics_with_span:
        assert (
            metric["attributes"]["sentry.client_sample_rate"]
            == kept_with_span / with_span
        )


def test_metrics_window_sampling_below_min_rate(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    sentry_init(_experiments={"metrics_target_per_second": {"test.counter": 0}})
    items = capture_items("trace_metric")
    record_lost_event_calls = capture_record_lost_event_calls()

    sentry_sdk.metrics.count("test.counter", 1)
    get_client().flush()

    assert items == []
    assert [call for call in record_lost_event_calls if call[1] == "trace_metric"] == [
        ("sample_rate", "trace_metric", None, 1),
    ]


@pytest.mark.parametrize("traces_sample_rate", [0.0, 1.0])
def test_metrics_window_sampling_drops_after_max_reached(
    sentry_init,
    traces_sample_rate,
    capture_items,
    capture_record_lost_event_calls,
):
    sentry_init(
        traces_sample_rate=traces_sample_rate,
        _experiments={
            "metrics_target_per_second": {
                "test.a": 250,
                "test.b": 250,
                "test.late": 2,
            }
        },
    )
    items = capture_items("trace_metric")
    record_lost_event_calls = capture_record_lost_event_calls()

    for name in ("test.a", "test.b"):
        for _ in range(1_260):
            sentry_sdk.metrics.count(name, 1)
    with sentry_sdk.start_span(name="test-span"):
        for _ in range(5):
            sentry_sdk.metrics.count("test.late", 1)

    get_client().flush()

    metrics = [item.payload for item in items]
    for name in ("test.a", "test.b"):
        sampled = [metric for metric in metrics if metric["name"] == name]
        assert len(sampled) == 1_250
        for metric in sampled:
            assert metric["attributes"]["sentry.client_sample_rate"] == 1_250 / 1_260

    late = [metric for metric in metrics if metric["name"] == "test.late"]
    if traces_sample_rate:
        assert len(late) == 5
        lost = 20
    else:
        # The window is full, but the first metric of a new name is still kept.
        assert len(late) == 1
        lost = 24

    assert [call for call in record_lost_event_calls if call[1] == "trace_metric"] == [
        ("sample_rate", "trace_metric", None, lost),
    ]


@pytest.mark.skipif(
    sys.platform == "win32"
    or not hasattr(os, "fork")
    or not hasattr(os, "register_at_fork"),
    reason="requires POSIX fork and os.register_at_fork (Python 3.7+)",
)
def test_metrics_batcher_lock_reset_in_child_after_fork(sentry_init):
    """Regression test for the MetricsBatcher fork-deadlock fix.

    If os.fork() runs while another thread holds MetricsBatcher._lock,
    the child inherits the lock locked. The holding thread does not
    exist in the child, so the lock can never be released and
    _ensure_thread deadlocks forever. The after-fork hook must replace
    the lock with a fresh one in the child and reset
    _flusher / _flusher_pid / _buffer / _active / _flush_event.
    """
    sentry_init()
    batcher = sentry_sdk.get_client().metrics_batcher
    assert batcher is not None

    original_lock = batcher._lock
    original_lock.acquire()

    batcher._buffer.append(object())
    batcher._active.flag = True
    batcher._flush_event.set()
    batcher._running = False

    pid = os.fork()
    if pid == 0:
        replaced = batcher._lock is not original_lock
        unheld = batcher._lock.acquire(blocking=False)

        flusher_reset = batcher._flusher is None and batcher._flusher_pid is None
        buffer_reset = len(batcher._buffer) == 0
        active_reset = not getattr(batcher._active, "flag", False)
        event_reset = not batcher._flush_event.is_set()
        running_reset = batcher._running is True

        os._exit(
            0
            if replaced
            and unheld
            and flusher_reset
            and buffer_reset
            and active_reset
            and event_reset
            and running_reset
            else 1
        )

    original_lock.release()
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
