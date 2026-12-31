import json

import pytest
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk


def test_top_level_api(sentry_init, capture_items):
    sentry_init()

    items = capture_items("trace_metric")

    sentry_sdk.set_attribute("set", "value")
    sentry_sdk.set_attributes(
        {
            "set1": "value1",
            "set2": "value2",
            "discarded": 47,
        }
    )
    sentry_sdk.set_attribute("removed", "value")
    sentry_sdk.remove_attribute("removed")
    sentry_sdk.remove_attribute("discarded")
    # Attempting to remove a nonexistent attribute should not raise
    sentry_sdk.remove_attribute("nonexistent")

    sentry_sdk.metrics.count("test", 1)
    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert metric["attributes"]["set"] == "value"
    assert metric["attributes"]["set1"] == "value1"
    assert metric["attributes"]["set2"] == "value2"
    assert "removed" not in metric["attributes"]
    assert "discarded" not in metric["attributes"]


def test_scope_precedence(sentry_init, capture_items):
    # Order of precedence, from most important to least:
    # 1. telemetry attributes (directly supplying attributes on creation or using set_attribute)
    # 2. current scope attributes
    # 3. isolation scope attributes
    # 4. global scope attributes
    sentry_init()

    items = capture_items("trace_metric")

    global_scope = sentry_sdk.get_global_scope()
    global_scope.set_attribute("global.attribute", "global")
    global_scope.set_attribute("overwritten.attribute", "global")

    isolation_scope = sentry_sdk.get_isolation_scope()
    isolation_scope.set_attribute("isolation.attribute", "isolation")
    isolation_scope.set_attribute("overwritten.attribute", "isolation")

    current_scope = sentry_sdk.get_current_scope()
    current_scope.set_attribute("current.attribute", "current")
    current_scope.set_attribute("overwritten.attribute", "current")

    sentry_sdk.metrics.count("test", 1)
    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert metric["attributes"]["global.attribute"] == "global"
    assert metric["attributes"]["isolation.attribute"] == "isolation"
    assert metric["attributes"]["current.attribute"] == "current"

    assert metric["attributes"]["overwritten.attribute"] == "current"


def test_telemetry_precedence(sentry_init, capture_items):
    # Order of precedence, from most important to least:
    # 1. telemetry attributes (directly supplying attributes on creation or using set_attribute)
    # 2. current scope attributes
    # 3. isolation scope attributes
    # 4. global scope attributes
    sentry_init()

    items = capture_items("trace_metric")

    global_scope = sentry_sdk.get_global_scope()
    global_scope.set_attribute("global.attribute", "global")
    global_scope.set_attribute("overwritten.attribute", "global")

    isolation_scope = sentry_sdk.get_isolation_scope()
    isolation_scope.set_attribute("isolation.attribute", "isolation")
    isolation_scope.set_attribute("overwritten.attribute", "isolation")

    current_scope = sentry_sdk.get_current_scope()
    current_scope.set_attribute("current.attribute", "current")
    current_scope.set_attribute("overwritten.attribute", "current")

    sentry_sdk.metrics.count(
        "test",
        1,
        attributes={
            "telemetry.attribute": "telemetry",
            "overwritten.attribute": "telemetry",
        },
    )

    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert metric["attributes"]["global.attribute"] == "global"
    assert metric["attributes"]["isolation.attribute"] == "isolation"
    assert metric["attributes"]["current.attribute"] == "current"
    assert metric["attributes"]["telemetry.attribute"] == "telemetry"

    assert metric["attributes"]["overwritten.attribute"] == "telemetry"


def test_attribute_out_of_scope(sentry_init, capture_items):
    sentry_init()

    items = capture_items("trace_metric")

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("outofscope.attribute", "out of scope")

    sentry_sdk.metrics.count("test", 1)

    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert "outofscope.attribute" not in metric["attributes"]


def test_remove_attribute(sentry_init, capture_items):
    sentry_init()

    items = capture_items("trace_metric")

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("some.attribute", 123)
        scope.remove_attribute("some.attribute")

        sentry_sdk.metrics.count("test", 1)

    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    assert "some.attribute" not in metric["attributes"]


def test_scope_attributes_preserialized(sentry_init, capture_items):
    def before_send_metric(metric, _):
        # Scope attrs show up serialized in before_send
        assert isinstance(metric["attributes"]["instance"], str)
        assert isinstance(metric["attributes"]["dictionary"], str)

        return metric

    sentry_init(before_send_metric=before_send_metric)

    items = capture_items("trace_metric")

    class Cat:
        pass

    instance = Cat()
    dictionary = {"color": "tortoiseshell"}

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("instance", instance)
        scope.set_attribute("dictionary", dictionary)

        # Scope attrs are stored preserialized
        assert isinstance(scope._attributes["instance"], str)
        assert isinstance(scope._attributes["dictionary"], str)

        sentry_sdk.metrics.count("test", 1)

    sentry_sdk.flush()

    metrics = [item.payload for item in items]
    (metric,) = metrics

    # Attrs originally from the scope are serialized when sent
    assert isinstance(metric["attributes"]["instance"], str)
    assert isinstance(metric["attributes"]["dictionary"], str)


def test_user_attributes(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={"user_info": True},
    )

    items = capture_items("trace_metric", "span")

    sentry_sdk.set_user(
        {
            "id": "123456",
            "username": "username",
            "email": "username@example.com",
            "ip_address": "127.0.0.1",
        }
    )

    with sentry_sdk.start_span(name="login"):
        sentry_sdk.metrics.count("test", 1)

    sentry_sdk.flush()

    metric, span = [item.payload for item in items]

    assert metric["attributes"][ATTRIBUTE.USER_ID] == "123456"
    assert metric["attributes"][ATTRIBUTE.USER_NAME] == "username"
    assert metric["attributes"][ATTRIBUTE.USER_EMAIL] == "username@example.com"
    assert metric["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"

    assert span["attributes"][ATTRIBUTE.USER_ID] == "123456"
    assert span["attributes"][ATTRIBUTE.USER_NAME] == "username"
    assert span["attributes"][ATTRIBUTE.USER_EMAIL] == "username@example.com"
    assert span["attributes"][ATTRIBUTE.USER_IP_ADDRESS] == "127.0.0.1"


@pytest.mark.parametrize(
    "bad_value, expected",
    [
        (float("inf"), "inf"),
        (float("-inf"), "-inf"),
        (float("nan"), "nan"),
    ],
)
def test_unserializable_attributes(sentry_init, capture_items, bad_value, expected):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.traces.start_span(name="login", attributes={"bad_attr": bad_value}):
        pass

    sentry_sdk.flush()

    assert items

    (span,) = [item.payload for item in items]

    assert "bad_attr" in span["attributes"]
    assert span["attributes"]["bad_attr"] == expected


def test_lone_surrogates_in_attributes_replaced(sentry_init, capture_items):
    sentry_init(traces_sample_rate=1.0)

    items = capture_items("log", "trace_metric", "span")

    # What os.fsdecode returns for a non-UTF-8 file name on Linux and macOS
    name = b"report-\xff.csv".decode("utf-8", "surrogateescape")

    sentry_sdk.set_attribute("file.name", name)
    sentry_sdk.set_attribute("file.names", [name, "ok-\U0001f600.csv"])
    sentry_sdk.set_attribute("valid", "Grüße \U0001f600")

    sentry_sdk.logger.info("log")
    sentry_sdk.metrics.count("metric", 1)
    with sentry_sdk.traces.start_span(name="span"):
        pass

    sentry_sdk.flush()

    assert sorted(item.type for item in items) == ["log", "span", "trace_metric"]

    for item in items:
        attributes = item.payload["attributes"]
        assert attributes["file.name"] == "report-\ufffd.csv"
        assert attributes["file.names"] == ["report-\ufffd.csv", "ok-\U0001f600.csv"]
        assert attributes["valid"] == "Grüße \U0001f600"


def _reject_nonstandard_number(token):
    raise ValueError(f"Not a JSON number: {token}")


@pytest.mark.parametrize(
    "bad_value, expected",
    [
        ([1.25, float("nan")], "[1.25, nan]"),
        ([float("nan")], "[nan]"),
        ((1.25, float("inf")), "(1.25, inf)"),
        ([float("-inf"), 0.0], "[-inf, 0.0]"),
        ((float("nan"), float("inf")), "(nan, inf)"),
    ],
)
def test_non_finite_float_array_attributes(
    sentry_init, capture_envelopes, bad_value, expected
):
    sentry_init(traces_sample_rate=1.0)
    envelopes = capture_envelopes()

    sentry_sdk.logger.info("healthy sibling", attributes={"finite": (1.25, -0.0)})
    sentry_sdk.logger.info("non-finite array", attributes={"samples": bad_value})
    sentry_sdk.metrics.count("metric", 1, attributes={"samples": bad_value})
    with sentry_sdk.traces.start_span(name="span", attributes={"samples": bad_value}):
        pass

    sentry_sdk.flush()

    by_type = {}
    for envelope in envelopes:
        for item in envelope.items:
            if item.type in ("log", "trace_metric", "span"):
                parsed = json.loads(
                    item.get_bytes(), parse_constant=_reject_nonstandard_number
                )
                by_type.setdefault(item.type, []).extend(parsed["items"])

    assert len(by_type["log"]) == 2
    assert by_type["log"][0]["body"] == "healthy sibling"
    assert by_type["log"][0]["attributes"]["finite"] == {
        "value": [1.25, -0.0],
        "type": "array",
    }
    assert by_type["log"][1]["attributes"]["samples"] == {
        "value": expected,
        "type": "string",
    }
    assert by_type["trace_metric"][0]["attributes"]["samples"] == {
        "value": expected,
        "type": "string",
    }
    assert by_type["span"][0]["attributes"]["samples"] == {
        "value": expected,
        "type": "string",
    }


def test_non_finite_floats_injected_in_before_send_log(sentry_init, capture_envelopes):
    def before_send_log(log, _):
        log["attributes"]["scalar_nan"] = float("nan")
        log["attributes"]["scalar_inf"] = float("-inf")
        log["attributes"]["array_nan"] = [1.25, float("nan")]
        log["attributes"]["array_finite"] = [1.25, -0.0]
        return log

    sentry_init(before_send_log=before_send_log)
    envelopes = capture_envelopes()

    sentry_sdk.logger.info("before_send mutation")
    sentry_sdk.flush()

    log_items = [
        item for envelope in envelopes for item in envelope.items if item.type == "log"
    ]
    assert len(log_items) == 1
    parsed = json.loads(
        log_items[0].get_bytes(), parse_constant=_reject_nonstandard_number
    )
    attrs = parsed["items"][0]["attributes"]
    assert attrs["scalar_nan"] == {"value": "nan", "type": "string"}
    assert attrs["scalar_inf"] == {"value": "-inf", "type": "string"}
    assert attrs["array_nan"] == {"value": "[1.25, nan]", "type": "string"}
    assert attrs["array_finite"] == {"value": [1.25, -0.0], "type": "array"}
