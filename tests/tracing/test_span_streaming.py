import re
import sys
import time
from datetime import datetime, timezone
from unittest import mock

import pytest
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.profiler.continuous_profiler import get_profiler_id
from sentry_sdk.traces import (
    NoOpSpan,
    Span,
    SpanStatus,
)

minimum_python_38 = pytest.mark.skipif(
    sys.version_info < (3, 8), reason="Asyncio tests need Python >= 3.8"
)


def test_start_span(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment") as segment:
        assert segment._is_segment() is True
        with sentry_sdk.start_span(name="child") as child:
            assert child._is_segment() is False
            assert child._segment == segment

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    child, segment = spans

    assert segment["name"] == "segment"
    assert segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"
    assert child["name"] == "child"
    assert child["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert segment["is_segment"] is True
    assert "parent_span_id" not in segment
    assert child["is_segment"] is False
    assert child["parent_span_id"] == segment["span_id"]
    assert child["trace_id"] == segment["trace_id"]

    assert segment["start_timestamp"] is not None
    assert child["start_timestamp"] is not None
    assert segment["end_timestamp"] is not None
    assert child["end_timestamp"] is not None

    assert child["status"] == "ok"
    assert segment["status"] == "ok"


def test_start_span_no_context_manager(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    segment = sentry_sdk.start_span(name="segment")
    child = sentry_sdk.start_span(name="child")
    assert child._segment == segment
    child.end()
    segment.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    child, segment = spans

    assert segment["name"] == "segment"
    assert segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"
    assert child["name"] == "child"
    assert child["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert segment["is_segment"] is True
    assert child["is_segment"] is False
    assert child["parent_span_id"] == segment["span_id"]
    assert child["trace_id"] == segment["trace_id"]

    assert segment["start_timestamp"] is not None
    assert child["start_timestamp"] is not None
    assert segment["end_timestamp"] is not None
    assert child["end_timestamp"] is not None

    assert child["status"] == "ok"
    assert segment["status"] == "ok"


@pytest.mark.parametrize(
    "start_timestamp,end_timestamp",
    [
        (1700000000.0, 1700000005.5),
        (1700000000, 1700000005),
        (
            datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc),
            datetime(2023, 11, 14, 22, 13, 25, 500000, tzinfo=timezone.utc),
        ),
    ],
)
def test_start_span_custom_timestamps(
    sentry_init, capture_items, start_timestamp, end_timestamp
):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    segment = sentry_sdk.start_span(name="segment", start_timestamp=start_timestamp)
    child = sentry_sdk.start_span(name="child", start_timestamp=start_timestamp)
    child.end(end_timestamp=end_timestamp)
    segment.end(end_timestamp=end_timestamp)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    child, segment = spans

    expected_start = (
        start_timestamp.timestamp()
        if isinstance(start_timestamp, datetime)
        else start_timestamp
    )
    expected_end = (
        end_timestamp.timestamp()
        if isinstance(end_timestamp, datetime)
        else end_timestamp
    )

    for span in (segment, child):
        assert span["start_timestamp"] == pytest.approx(expected_start)
        assert span["end_timestamp"] == pytest.approx(expected_end)


def test_start_span_custom_start_timestamp_no_end_timestamp(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    start_timestamp = time.time() - 10

    with sentry_sdk.start_span(name="segment", start_timestamp=start_timestamp):
        pass

    before_flush = time.time()
    sentry_sdk.flush()
    (segment,) = [item.payload for item in items]

    assert segment["start_timestamp"] == pytest.approx(start_timestamp)
    assert start_timestamp + 10 <= segment["end_timestamp"] <= before_flush


def test_start_span_invalid_start_timestamp(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    before = time.time()
    with sentry_sdk.start_span(name="segment", start_timestamp="not a timestamp"):
        pass
    after = time.time()

    sentry_sdk.flush()
    (segment,) = [item.payload for item in items]

    assert before <= segment["start_timestamp"] <= after
    assert segment["start_timestamp"] <= segment["end_timestamp"] <= after


@pytest.mark.parametrize(
    "sentry_init_kwargs",
    [
        {"traces_sample_rate": 0.0},
        {"traces_sample_rate": 1.0, "ignore_spans": ["ignored"]},
    ],
)
def test_start_span_custom_start_timestamp_noop_span(
    sentry_init, capture_items, sentry_init_kwargs
):
    sentry_init(**sentry_init_kwargs)

    items = capture_items("span")

    with sentry_sdk.start_span(name="ignored", start_timestamp=1700000000.0) as span:
        assert isinstance(span, NoOpSpan)
        with sentry_sdk.start_span(name="child", start_timestamp=1700000000.0) as child:
            assert isinstance(child, NoOpSpan)

    sentry_sdk.flush()
    assert items == []


def test_span_sampled_when_created(sentry_init, capture_items):
    # Test that if a span is created without the context manager, it is sampled
    # at start_span() time

    def traces_sampler(sampling_context):
        assert (
            "delayed_attribute" not in sampling_context["transaction_context"]["data"]
        )
        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    items = capture_items("span")

    segment = sentry_sdk.start_span(name="segment")
    segment.set_attribute("delayed_attribute", 12)
    segment.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (segment,) = spans

    assert segment["name"] == "segment"
    assert segment["attributes"]["delayed_attribute"] == 12


def test_start_span_attributes(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment", attributes={"my_attribute": "my_value"}):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "segment"
    assert span["attributes"]["my_attribute"] == "my_value"


def test_start_span_attributes_in_traces_sampler(sentry_init, capture_items):
    def traces_sampler(sampling_context):
        assert "data" in sampling_context["transaction_context"]
        assert "my_attribute" in sampling_context["transaction_context"]["data"]
        assert (
            sampling_context["transaction_context"]["data"]["my_attribute"]
            == "my_value"
        )
        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment", attributes={"my_attribute": "my_value"}):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "segment"
    assert span["attributes"]["my_attribute"] == "my_value"


def test_start_span_formatted_attributes_in_traces_sampler(sentry_init, capture_items):
    def traces_sampler(sampling_context):
        data = sampling_context["transaction_context"]["data"]
        assert data["tupleattr"] == ["a", "b"]
        assert data["mixedlistattr"] == "[1, 'a']"
        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(
        name="segment",
        attributes={"tupleattr": ("a", "b"), "mixedlistattr": [1, "a"]},
    ):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["attributes"]["tupleattr"] == ["a", "b"]
    assert span["attributes"]["mixedlistattr"] == "[1, 'a']"


def test_sampling_context(sentry_init, capture_items):
    received_trace_id = None

    def traces_sampler(sampling_context):
        nonlocal received_trace_id

        assert "trace_id" in sampling_context["transaction_context"]
        received_trace_id = sampling_context["transaction_context"]["trace_id"]

        assert "parent_span_id" in sampling_context["transaction_context"]
        assert sampling_context["transaction_context"]["parent_span_id"] is None

        assert "parent_sampled" in sampling_context
        assert sampling_context["parent_sampled"] is None

        assert "data" in sampling_context["transaction_context"]

        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="span") as span:
        trace_id = span._trace_id

    assert received_trace_id == trace_id

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1


def test_before_send_span_basic(sentry_init, capture_items):
    def before_send_span(span, hint):
        assert isinstance(span, dict)

        span["name"] = "Better span name"
        del span["attributes"]["drop"]
        span["attributes"]["sanitize"] = "[Removed]"
        span["attributes"]["add"] = "new"

        return span

    sentry_init(
        traces_sample_rate=1.0,
        before_send_span=before_send_span,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(
        name="span",
        attributes={
            "drop": True,
            "sanitize": "myamazingpassword",
        },
    ):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "Better span name"
    assert "drop" not in span["attributes"]
    assert span["attributes"]["sanitize"] == "[Removed]"
    assert span["attributes"]["add"] == "new"


@pytest.mark.parametrize(
    "return_value",
    [None, {}, {"not_a_span": True}],
)
def test_before_send_span_invalid_return_value(
    sentry_init, capture_items, return_value
):
    def before_send_span(span, hint):
        # Spans can't be dropped in before_send_span, so unsupported return
        # values will be ignored
        return return_value

    sentry_init(
        traces_sample_rate=1.0,
        before_send_span=before_send_span,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="span"):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "span"


def test_before_send_span_unsupported_edit(sentry_init, capture_items):
    def before_send_span(span, hint):
        # Anything beyond attribute and name changes will be ignored
        span["trace_id"] = "my-trace-id"
        span["links"][0]["attributes"]["kind"] = "changed"

        return span

    sentry_init(
        traces_sample_rate=1.0,
        before_send_span=before_send_span,
    )

    items = capture_items("span")

    link = {"trace_id": "a" * 32, "span_id": "b" * 16, "attributes": {"kind": "a"}}
    with sentry_sdk.start_span(name="span", links=[link]):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "span"
    assert span["trace_id"] != "my-trace-id"
    assert span["links"][0]["attributes"]["kind"] == {"type": "string", "value": "a"}


def test_before_send_span_doesnt_receive_ignored_spans(sentry_init, capture_items):
    before_send_span_called = False

    def before_send_span(span, hint):
        nonlocal before_send_span_called
        before_send_span_called = True
        return span

    sentry_init(
        traces_sample_rate=1.0,
        before_send_span=before_send_span,
        ignore_spans=[
            "ignored",
        ],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="ignored"):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert not spans
    assert not before_send_span_called


@pytest.mark.tests_internal_exceptions
def test_before_send_span_raises_does_not_crash_application(sentry_init, capture_items):
    def before_send_span(span, hint):
        # Mutate the span before raising to ensure the partial mutation
        # is discarded when the exception is raised.
        span["name"] = "Mutated span name"
        span["attributes"]["mutated"] = True
        raise ValueError("before_send_span error")

    sentry_init(
        traces_sample_rate=1.0,
        before_send_span=before_send_span,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="span", attributes={"original": "value"}):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # The exception in before_send_span is swallowed and the original,
    # unmodified span is sent.
    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "span"
    assert span["attributes"]["original"] == "value"
    assert "mutated" not in span["attributes"]


def test_span_attributes(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(
        name="segment", attributes={"attribute1": "value"}
    ) as span:
        assert span.get_attributes()["attribute1"] == "value"
        span.set_attribute("attribute2", 47)
        span.remove_attribute("attribute1")
        span.set_attributes({"attribute3": 4.5, "attribute4": False})
        assert "attribute1" not in span.get_attributes()
        attributes = span.get_attributes()
        assert attributes["attribute2"] == 47
        assert attributes["attribute3"] == 4.5
        assert attributes["attribute4"] is False

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "segment"
    assert "attribute1" not in span["attributes"]
    assert span["attributes"]["attribute2"] == 47
    assert span["attributes"]["attribute3"] == 4.5
    assert span["attributes"]["attribute4"] is False


def test_span_attributes_serialize_early(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    class Class:
        pass

    with sentry_sdk.start_span(name="span") as span:
        span.set_attributes(
            {
                # arrays of different types will be serialized
                "attribute1": [123, "text"],
                # so will custom class instances
                "attribute2": Class(),
            }
        )
        attributes = span.get_attributes()
        assert isinstance(attributes["attribute1"], str)
        assert attributes["attribute1"] == "[123, 'text']"
        assert isinstance(attributes["attribute2"], str)
        assert "Class" in attributes["attribute2"]

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["attributes"]["attribute1"] == "[123, 'text']"
    assert "Class" in span["attributes"]["attribute2"]


def test_span_links(sentry_init, capture_envelopes):
    sentry_init(
        traces_sample_rate=1.0,
    )

    envelopes = capture_envelopes()

    previous_trace = {
        "trace_id": "627a2885119dcc8184fae7eef09438cb",
        "span_id": "6c71fc6b09b8b716",
        "sampled": True,
        "attributes": {ATTRIBUTE.SENTRY_LINK_TYPE: "previous_trace"},
    }
    with sentry_sdk.start_span(name="parent", links=[previous_trace]) as span:
        span.add_link({"trace_id": "a" * 32, "span_id": "b" * 16})
        span.add_links(
            [
                {
                    "trace_id": "c" * 32,
                    "span_id": "d" * 16,
                    "sampled": False,
                    "attributes": {
                        ATTRIBUTE.MESSAGING_MESSAGE_ID: "1",
                        "retries": 2,
                    },
                }
            ]
        )
        with sentry_sdk.start_span(name="child"):
            ...
        # span keeps its own copy.
        previous_trace["attributes"][ATTRIBUTE.SENTRY_LINK_TYPE] = "changed"

    sentry_sdk.flush()
    child, span = envelopes[0].items[0].payload.json["items"]

    # empty `links` array is omitted.
    assert "links" not in child
    assert span["links"] == [
        {
            "trace_id": "627a2885119dcc8184fae7eef09438cb",
            "span_id": "6c71fc6b09b8b716",
            "sampled": True,
            "attributes": {
                ATTRIBUTE.SENTRY_LINK_TYPE: {
                    "type": "string",
                    "value": "previous_trace",
                }
            },
        },
        {"trace_id": "a" * 32, "span_id": "b" * 16},
        {
            "trace_id": "c" * 32,
            "span_id": "d" * 16,
            "sampled": False,
            "attributes": {
                ATTRIBUTE.MESSAGING_MESSAGE_ID: {"type": "string", "value": "1"},
                "retries": {"type": "integer", "value": 2},
            },
        },
    ]


def test_span_links_on_noop_span(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=0.0,
    )

    items = capture_items("span")

    link = {"trace_id": "a" * 32, "span_id": "b" * 16}
    with sentry_sdk.start_span(name="parent", links=[link]) as span:
        assert isinstance(span, NoOpSpan)
        span.add_link(link)
        span.add_links([link])

    sentry_sdk.flush()
    assert items == []


def test_traces_sampler_drops_span(sentry_init, capture_items):
    def traces_sampler(sampling_context):
        assert "data" in sampling_context["transaction_context"]
        assert "drop" in sampling_context["transaction_context"]["data"]

        if sampling_context["transaction_context"]["data"]["drop"] is True:
            return 0.0

        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="dropped", attributes={"drop": True}):
        ...
    with sentry_sdk.start_span(name="retained", attributes={"drop": False}):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["name"] == "retained"
    assert span["attributes"]["drop"] is False


@pytest.mark.tests_internal_exceptions
def test_traces_sampler_exception_unsamples(sentry_init, capture_items):
    def traces_sampler(sampling_context):
        raise ValueError("traces_sampler error")

    sentry_init(
        traces_sampler=traces_sampler,
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        ...

    sentry_sdk.flush()

    spans = [item.payload for item in items]

    assert not spans


def test_traces_sampler_called_once_per_segment(sentry_init):
    traces_sampler_called = 0
    span_name_in_traces_sampler = None

    def traces_sampler(sampling_context):
        nonlocal traces_sampler_called, span_name_in_traces_sampler
        traces_sampler_called += 1
        span_name_in_traces_sampler = sampling_context["transaction_context"]["name"]
        return 1.0

    sentry_init(
        traces_sampler=traces_sampler,
    )

    with sentry_sdk.start_span(name="segment") as segment:
        with sentry_sdk.start_span(name="child1"):
            ...
        with sentry_sdk.start_span(name="child2"):
            with sentry_sdk.start_span(name="child3"):
                ...

    assert traces_sampler_called == 1
    assert span_name_in_traces_sampler == segment.name


def test_start_inactive_span(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment") as segment:
        with sentry_sdk.start_span(name="child1", active=False):
            with sentry_sdk.start_span(name="child2"):
                # Should have segment as parent since child1 is inactive
                pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 3
    child2, child1, segment = spans

    assert segment["is_segment"] is True
    assert segment["name"] == "segment"
    assert segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert child1["is_segment"] is False
    assert child1["name"] == "child1"
    assert child1["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"
    assert child1["parent_span_id"] == segment["span_id"]
    assert child1["trace_id"] == segment["trace_id"]

    assert child2["is_segment"] is False
    assert child2["name"] == "child2"
    assert child2["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"
    assert child2["parent_span_id"] == segment["span_id"]
    assert child2["trace_id"] == segment["trace_id"]


def test_start_span_override_parent(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment") as segment:
        with sentry_sdk.start_span(name="child1"):
            with sentry_sdk.start_span(name="child2", parent_span=segment):
                pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 3
    child2, child1, segment = spans

    assert segment["name"] == "segment"
    assert segment["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert child1["name"] == "child1"
    assert child1["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert child2["name"] == "child2"
    assert child2["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment"

    assert segment["is_segment"] is True

    assert child1["is_segment"] is False
    assert child1["parent_span_id"] == segment["span_id"]
    assert child1["trace_id"] == segment["trace_id"]

    assert child2["is_segment"] is False
    assert child2["parent_span_id"] == segment["span_id"]
    assert child2["trace_id"] == segment["trace_id"]


def test_sibling_segments(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment1"):
        ...

    with sentry_sdk.start_span(name="segment2"):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    segment1, segment2 = spans

    assert segment1["name"] == "segment1"
    assert segment1["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment1"
    assert segment1["is_segment"] is True
    assert "parent_span_id" not in segment1

    assert segment2["name"] == "segment2"
    assert segment2["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment2"
    assert segment2["is_segment"] is True
    assert "parent_span_id" not in segment2

    assert segment1["trace_id"] == segment2["trace_id"]


def test_sibling_segments_new_trace(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment1"):
        ...

    sentry_sdk.new_trace()

    with sentry_sdk.start_span(name="segment2"):
        ...

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2

    (segment1,) = (span for span in spans if span["name"] == "segment1")
    assert segment1["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment1"
    assert segment1["is_segment"] is True
    assert "parent_span_id" not in segment1

    (segment2,) = (span for span in spans if span["name"] == "segment2")
    assert segment2["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME] == "segment2"
    assert segment2["is_segment"] is True
    assert "parent_span_id" not in segment2

    assert segment1["trace_id"] != segment2["trace_id"]


def test_continue_trace_sampled(sentry_init, capture_items):
    sentry_init(
        # parent sampling decision takes precedence over traces_sample_rate
        traces_sample_rate=0.0,
    )

    items = capture_items("span")

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"
    sample_rand = "0.222222"
    sampled = "1"

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-{sampled}",
            "baggage": f"sentry-trace_id={trace_id},sentry-sample_rate=0.5,sentry-sample_rand={sample_rand}",
        }
    )

    with sentry_sdk.start_span(name="segment") as span:
        ...

    assert span.sampled is True
    assert span.trace_id == trace_id
    assert span._parent_span_id == parent_span_id
    assert span._sample_rand == float(sample_rand)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (segment,) = spans

    assert segment["is_segment"] is True
    assert segment["parent_span_id"] == parent_span_id
    assert segment["trace_id"] == trace_id


def test_continue_trace_unsampled(sentry_init, capture_items):
    sentry_init(
        # parent sampling decision takes precedence over traces_sample_rate
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"
    sample_rand = "0.999999"
    sampled = "0"

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-{sampled}",
            "baggage": f"sentry-trace_id={trace_id},sentry-sample_rate=0.5,sentry-sample_rand={sample_rand}",
        }
    )

    with sentry_sdk.start_span(name="segment") as span:
        ...

    assert span.sampled is False
    assert span.name == "segment"
    assert span.trace_id == trace_id
    assert span.span_id != "0000000000000000"

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 0


@pytest.mark.parametrize(
    ("sample_rand", "expected_sampled", "expected_outcome"),
    [
        ("0.100000", True, None),
        ("0.250000", False, "backpressure"),
        ("0.300000", False, "backpressure"),
        ("0.500000", False, "sample_rate"),
        ("0.700000", False, "sample_rate"),
    ],
)
def test_backpressure_outcome(
    sentry_init,
    capture_items,
    capture_record_lost_event_calls,
    sample_rand,
    expected_sampled,
    expected_outcome,
):
    sentry_init(
        traces_sample_rate=0.5,
        enable_backpressure_handling=True,
    )

    items = capture_items("span")
    record_lost_event_calls = capture_record_lost_event_calls()

    client = sentry_sdk.get_client()
    client.monitor._downsample_factor = 1

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}",
            "baggage": f"sentry-trace_id={trace_id},sentry-sample_rand={sample_rand}",
        }
    )

    with sentry_sdk.start_span(name="span") as span:
        pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Original traces_sample_rate is 0.5, downsampled sample rate is 0.25, so:
    # - sample_rand < 0.25 -> sampled
    # - 0.25 < sample_rand < 0.5 -> unsampled because of backpressure (would've been sampled if no backpressure)
    # - 0.5 < sample_rand -> unsampled because of sampling rate

    assert span.sampled is expected_sampled

    if expected_sampled:
        assert len(spans) == 1
        assert not record_lost_event_calls
    else:
        assert len(spans) == 0
        assert record_lost_event_calls == [
            (expected_outcome, "span", None, 1),
        ]


def test_continue_trace_no_sample_rand(sentry_init, capture_items):
    sentry_init(
        # parent sampling decision takes precedence over traces_sample_rate
        traces_sample_rate=0.0,
    )

    items = capture_items("span")

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"
    sampled = "1"

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-{sampled}",
            "baggage": f"sentry-trace_id={trace_id},sentry-sample_rate=0.5",
        }
    )

    with sentry_sdk.start_span(name="segment") as span:
        ...

    assert span.sampled is True
    assert span.trace_id == trace_id
    assert span._parent_span_id == parent_span_id
    assert isinstance(span._sample_rand, float)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (segment,) = spans

    assert segment["is_segment"] is True
    assert segment["parent_span_id"] == parent_span_id
    assert segment["trace_id"] == trace_id


@pytest.mark.parametrize(
    "traces_sample_rate",
    (
        0.0,
        1.0,
        # traces_sample_rate=None means tracing without performance: don't make
        # any sampling decisions; defer downstream
        None,
    ),
)
def test_outgoing_traceparent_and_baggage_head_sdk(sentry_init, traces_sample_rate):
    if traces_sample_rate == 0.0:
        expected_sampled = False
    elif traces_sample_rate == 1.0:
        expected_sampled = True
    elif traces_sample_rate is None:
        expected_sampled = None

    sentry_init(
        traces_sample_rate=traces_sample_rate,
    )

    sentry_sdk.new_trace()

    with sentry_sdk.start_span(name="span") as span:
        assert span.sampled is expected_sampled

        trace_id = span.trace_id

        traceparent = sentry_sdk.get_traceparent()

        if expected_sampled is True:
            span_id = span.span_id
            assert traceparent == f"{trace_id}-{span_id}-1"
        elif expected_sampled is False:
            span_id = span.span_id
            assert traceparent == f"{trace_id}-{span_id}-0"
        elif expected_sampled is None:
            # Tracing without performance, span ID comes from the propagation
            # context on the scope
            span_id = (
                sentry_sdk.get_current_scope().get_active_propagation_context().span_id
            )
            assert traceparent == f"{trace_id}-{span_id}"

        baggage = sentry_sdk.get_baggage()
        baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))

        assert "sentry-trace_id" in baggage_items
        assert baggage_items["sentry-trace_id"] == trace_id

        if expected_sampled is None:
            assert "sentry-sampled" not in baggage_items
        else:
            assert baggage_items["sentry-sample_rate"] == str(traces_sample_rate)
            assert "sentry-sample_rand" in baggage_items

            assert "sentry-sampled" in baggage_items
            if expected_sampled is True:
                assert baggage_items["sentry-sampled"] == "true"
            elif expected_sampled is False:
                assert baggage_items["sentry-sampled"] == "false"


@pytest.mark.parametrize(
    "traces_sample_rate,parent_sampled",
    (
        (0.0, False),
        (0.0, True),
        (1.0, False),
        (1.0, True),
        # traces_sample_rate=None means tracing without performance: don't make
        # any sampling decisions on our end, propagate existing ones
        (None, False),
        (None, True),
    ),
)
def test_outgoing_traceparent_and_baggage_incoming_trace(
    sentry_init, traces_sample_rate, parent_sampled
):
    """The SDK respects a positive/negative incoming sampling decision."""
    # The case where the incoming trace has a deferred sampling decision is
    # tested separately in
    # test_outgoing_traceparent_and_baggage_incoming_trace_deferred
    sentry_init(
        traces_sample_rate=traces_sample_rate,
    )

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    incoming_baggage = {
        "sentry-trace_id": trace_id,
    }

    if parent_sampled is True:
        incoming_sentry_trace = f"{trace_id}-{parent_span_id}-1"
        incoming_baggage.update(
            {
                "sentry-sample_rate": "0.75",
                "sentry-sample_rand": "0.500000",
                "sentry-sampled": "true",
            }
        )
    elif parent_sampled is False:
        incoming_sentry_trace = f"{trace_id}-{parent_span_id}-0"
        incoming_baggage.update(
            {
                "sentry-sample_rate": "0.75",
                "sentry-sample_rand": "0.800000",
                "sentry-sampled": "false",
            }
        )

    sentry_sdk.continue_trace(
        {
            "sentry-trace": incoming_sentry_trace,
            "baggage": ",".join(
                sorted([f"{k}={v}" for k, v in incoming_baggage.items()])
            ),
        }
    )

    with sentry_sdk.start_span(name="span") as span:
        assert span.sampled is parent_sampled

        traceparent = sentry_sdk.get_traceparent()

        if traces_sample_rate is None:
            # TWP: Span ID will come from the propagation context in this case
            # (it doesn't even make sense to start a span explicitly as we do in
            # this test since tracing is turned off, but nothing should break
            # either)
            span_id = (
                sentry_sdk.get_current_scope().get_active_propagation_context().span_id
            )
            assert traceparent == f"{trace_id}-{span_id}"
        else:
            span_id = span.span_id
            assert (
                traceparent == f"{trace_id}-{span_id}-{'1' if parent_sampled else '0'}"
            )

        baggage = sentry_sdk.get_baggage()
        baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))

        # As we've received incoming baggage, we shouldn't modify it ourselves
        # and should propagate it as-is

        assert baggage_items == incoming_baggage


def test_outgoing_traceparent_and_baggage_inconsistent_incoming_trace(
    sentry_init,
):
    # We correctly propagate even if we get a sample_rate/sample_rand/sampled
    # baggage combination from upstream that doesn't align with the parent
    # sampling decision
    sentry_init(
        traces_sample_rate=1.0,
    )

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    # Baggage says sampled, sentry-trace says unsampled. sentry-trace takes
    # precedence
    incoming_sentry_trace = f"{trace_id}-{parent_span_id}-0"
    incoming_baggage = {
        "sentry-trace_id": trace_id,
        "sentry-sample_rate": "0.75",
        "sentry-sample_rand": "0.500000",
        "sentry-sampled": "true",
    }

    sentry_sdk.continue_trace(
        {
            "sentry-trace": incoming_sentry_trace,
            "baggage": ",".join(
                sorted([f"{k}={v}" for k, v in incoming_baggage.items()])
            ),
        }
    )

    with sentry_sdk.start_span(name="span") as span:
        assert span.sampled is False

        traceparent = sentry_sdk.get_traceparent()

        span_id = span.span_id
        assert traceparent == f"{trace_id}-{span_id}-0"

        # We shouldn't be updating incoming baggage
        baggage = sentry_sdk.get_baggage()
        baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))
        assert baggage_items == incoming_baggage


@pytest.mark.parametrize(
    "traces_sample_rate",
    (
        0.0,
        1.0,
        # traces_sample_rate=None means tracing without performance: don't make
        # any sampling decisions on our end, propagate existing ones
        None,
    ),
)
def test_outgoing_traceparent_and_baggage_incoming_trace_deferred(
    sentry_init, traces_sample_rate
):
    """The SDK handles a deferred incoming sampling decision correctly."""
    sentry_init(
        traces_sample_rate=traces_sample_rate,
    )

    if traces_sample_rate == 0.0:
        expected_sampled = False
    elif traces_sample_rate == 1.0:
        expected_sampled = True
    elif traces_sample_rate is None:
        expected_sampled = None

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    incoming_baggage = {"sentry-trace_id": trace_id, "sentry-sample_rand": "0.500000"}

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-",
            "baggage": ",".join(
                sorted([f"{k}={v}" for k, v in incoming_baggage.items()])
            ),
        }
    )

    with sentry_sdk.start_span(name="span") as span:
        assert span.sampled is expected_sampled

        traceparent = sentry_sdk.get_traceparent()

        if traces_sample_rate is None:
            # TWP: Span ID will come from the propagation context in this case
            # (it doesn't even make sense to start a span explicitly as we do in
            # this test since tracing is turned off, but nothing should break
            # either)
            span_id = (
                sentry_sdk.get_current_scope().get_active_propagation_context().span_id
            )
        else:
            span_id = span.span_id

        if expected_sampled is True:
            assert traceparent == f"{trace_id}-{span_id}-1"
        elif expected_sampled is False:
            assert traceparent == f"{trace_id}-{span_id}-0"
        elif expected_sampled is None:
            assert traceparent == f"{trace_id}-{span_id}"

        baggage = sentry_sdk.get_baggage()
        baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))

        assert baggage_items == incoming_baggage


def test_outgoing_traceparent_and_baggage_ignored_segment(sentry_init):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=[
            "ignored",
        ],
    )

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    incoming_baggage = {
        "sentry-trace_id": trace_id,
        "sentry-sample_rand": "0.500000",
        "sentry-sampled": "true",
        "sentry-sample_rate": "1.0",
    }

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-1",
            "baggage": ",".join(
                sorted([f"{k}={v}" for k, v in incoming_baggage.items()])
            ),
        }
    )

    with sentry_sdk.start_span(name="ignored") as span:
        assert span.sampled is False

        traceparent = sentry_sdk.get_traceparent()
        assert traceparent == f"{trace_id}-{span.span_id}-0"

        baggage = sentry_sdk.get_baggage()
        baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))
        assert baggage_items == incoming_baggage


def test_outgoing_traceparent_and_baggage_ignored_child_span(sentry_init):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=[
            "ignored",
        ],
    )

    trace_id = "0af7651916cd43dd8448eb211c80319c"
    parent_span_id = "b7ad6b7169203331"

    incoming_baggage = {
        "sentry-trace_id": trace_id,
        "sentry-sample_rand": "0.500000",
        "sentry-sample_rate": "1.0",
    }

    sentry_sdk.continue_trace(
        {
            "sentry-trace": f"{trace_id}-{parent_span_id}-1",
            "baggage": ",".join(
                sorted([f"{k}={v}" for k, v in incoming_baggage.items()])
            ),
        }
    )

    with sentry_sdk.start_span(name="span") as segment:
        assert segment.sampled is True

        with sentry_sdk.start_span(name="ignored") as child:
            assert child.sampled is False

            traceparent = sentry_sdk.get_traceparent()

            # The parent span ID in the traceparent will be the segment's ID,
            # NOT the child. As the child is ignored, it's not set on the scope
            # at all.
            assert traceparent == f"{trace_id}-{segment.span_id}-1"

            baggage = sentry_sdk.get_baggage()
            baggage_items = dict(tuple(item.split("=")) for item in baggage.split(","))
            assert baggage_items == incoming_baggage


def test_set_span_status(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="span") as span:
        span.status = SpanStatus.ERROR

    with sentry_sdk.start_span(name="span") as span:
        span.status = "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    (span1, span2) = spans

    assert span1["status"] == "error"
    assert span2["status"] == "error"


def test_set_span_status_on_error(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with pytest.raises(ValueError, match="oh no!"):
        with sentry_sdk.start_span(name="span") as span:
            raise ValueError("oh no!")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans

    assert span["status"] == "error"


def test_set_span_status_on_ignored_span(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="ignored") as span:
        span.status = "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 0


IGNORE_SPANS_CASES = [
    # no regexes
    ([], "/health", {}, False),
    ([{}], "/health", {}, False),
    (["/health"], "/health", {}, True),
    ([{"name": "/health"}], "/health", {}, True),
    ([{"attributes": {"custom": "custom"}}], "/health", {"custom": "custom"}, True),
    ([{"attributes": {"custom": "custom"}}], "/health", {}, False),
    (
        [{"name": "/nothealth", "attributes": {"custom": "custom"}}],
        "/health",
        {"custom": "custom"},
        False,
    ),
    (
        [{"name": "/health", "attributes": {"custom": "notcustom"}}],
        "/health",
        {"custom": "custom"},
        False,
    ),
    (
        [{"name": "/health", "attributes": {"custom": "custom"}}],
        "/health",
        {"custom": "custom"},
        True,
    ),
    # test cases with regexes
    ([re.compile("/hea.*")], "/health", {}, True),
    ([{"name": re.compile("/hea.*")}], "/health", {}, True),
    (
        [{"attributes": {"custom": re.compile("c.*")}}],
        "/health",
        {"custom": "custom"},
        True,
    ),
    ([{"attributes": {"custom": re.compile("c.*")}}], "/health", {}, False),
    (
        [
            {
                "name": re.compile("/nothea.*"),
                "attributes": {"custom": re.compile("c.*")},
            }
        ],
        "/health",
        {"custom": "custom"},
        False,
    ),
    (
        [
            {
                "name": re.compile("/hea.*"),
                "attributes": {"custom": re.compile("notc.*")},
            }
        ],
        "/health",
        {"custom": "custom"},
        False,
    ),
    (
        [
            {
                "name": re.compile("/hea.*"),
                "attributes": {"custom": re.compile("c.*")},
            }
        ],
        "/health",
        {"custom": "custom"},
        True,
    ),
    (
        [{"attributes": {"listattr": re.compile(r"\[.*\]")}}],
        "/a",
        {"listattr": [1, 2, 3]},
        False,
    ),
    # attributes are formatted before being matched
    (
        [{"attributes": {"tupleattr": ["a", "b"]}}],
        "/a",
        {"tupleattr": ("a", "b")},
        True,
    ),
    (
        [{"attributes": {"mixedlistattr": re.compile(r"\[1, 'a'\]")}}],
        "/a",
        {"mixedlistattr": [1, "a"]},
        True,
    ),
]


def test_ignore_spans_basic(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    lost_event_calls = capture_record_lost_event_calls()

    with sentry_sdk.start_span(name="ignored") as ignored_span:
        assert ignored_span.sampled is False

    with sentry_sdk.start_span(name="not ignored") as span:
        assert span.sampled is True

    sentry_sdk.flush()

    spans = [item.payload for item in items]

    assert len(spans) == 1
    (span,) = spans
    assert span["name"] == "not ignored"
    assert "parent_span_id" not in span

    assert len(lost_event_calls) == 1
    assert lost_event_calls[0] == ("ignored", "span", None, 1)


def test_ignore_spans_ignored_segment_drops_whole_tree(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    # Ignored segments should drop the whole span tree.
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    lost_event_calls = capture_record_lost_event_calls()

    with sentry_sdk.start_span(name="ignored") as ignored_span:
        assert ignored_span.sampled is False
        assert isinstance(ignored_span, NoOpSpan)

        with sentry_sdk.start_span(name="not ignored") as span1:
            assert span1.sampled is False
            assert isinstance(span1, NoOpSpan)

            with sentry_sdk.start_span(name="not ignored") as span2:
                assert span2.sampled is False
                assert isinstance(span2, NoOpSpan)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 0

    assert len(lost_event_calls) == 3
    for lost_event_call in lost_event_calls:
        assert lost_event_call == ("ignored", "span", None, 1)


def test_ignore_spans_ignored_segment_drops_whole_tree_explicit_parent_span(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    # Ignored segments should drop the whole span tree.
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    lost_event_calls = capture_record_lost_event_calls()

    ignored_span = sentry_sdk.start_span(name="ignored")
    assert isinstance(ignored_span, NoOpSpan)
    assert ignored_span.sampled is False

    span1 = sentry_sdk.start_span(name="not ignored 1", parent_span=ignored_span)
    assert isinstance(span1, NoOpSpan)
    assert span1.sampled is False

    span2 = sentry_sdk.start_span(name="not ignored 2", parent_span=ignored_span)
    assert isinstance(span2, NoOpSpan)
    assert span2.sampled is False

    span1.end()
    span2.end()
    ignored_span.end()

    sentry_sdk.flush()

    spans = [item.payload for item in items]

    assert len(spans) == 0

    assert len(lost_event_calls) == 3
    for lost_event_call in lost_event_calls:
        assert lost_event_call == ("ignored", "span", None, 1)


def test_ignore_spans_set_ignored_child_span_as_parent(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    # Ignored non-segment spans should NOT drop the whole subtree under them.
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    lost_event_calls = capture_record_lost_event_calls()

    with sentry_sdk.start_span(name="segment") as segment:
        assert segment.sampled is True

        with sentry_sdk.start_span(name="ignored") as ignored_span1:
            assert ignored_span1.sampled is False

            with sentry_sdk.start_span(name="ignored") as ignored_span2:
                assert ignored_span2.sampled is False

                with sentry_sdk.start_span(name="child") as span:
                    assert span.sampled is True
                    assert span._parent_span_id == segment.span_id

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    (child, segment) = spans
    assert segment["name"] == "segment"
    assert child["name"] == "child"
    assert child["parent_span_id"] == segment["span_id"]  # reparented to segment

    assert len(lost_event_calls) == 2
    for lost_event_call in lost_event_calls:
        assert lost_event_call == ("ignored", "span", None, 1)


def test_ignore_spans_set_ignored_child_span_as_parent_explicit_parent_span(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    # Ignored non-segment spans should NOT drop the whole subtree under them.
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    lost_event_calls = capture_record_lost_event_calls()

    segment = sentry_sdk.start_span(name="segment")
    assert not isinstance(segment, NoOpSpan)
    assert segment.sampled is True
    assert segment._parent_span_id is None

    ignored_span1 = sentry_sdk.start_span(name="ignored", parent_span=segment)
    assert isinstance(ignored_span1, NoOpSpan)
    assert ignored_span1.sampled is False

    ignored_span2 = sentry_sdk.start_span(name="ignored", parent_span=ignored_span1)
    assert isinstance(ignored_span2, NoOpSpan)
    assert ignored_span2.sampled is False

    span = sentry_sdk.start_span(name="child", parent_span=ignored_span2)
    assert not isinstance(span, NoOpSpan)
    assert span.sampled is True
    assert span._parent_span_id == segment.span_id
    span.end()

    ignored_span2.end()
    ignored_span1.end()
    segment.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    (child, segment) = spans
    assert segment["name"] == "segment"
    assert child["name"] == "child"
    assert child["parent_span_id"] == segment["span_id"]  # reparented to segment

    assert len(lost_event_calls) == 2
    for lost_event_call in lost_event_calls:
        assert lost_event_call == ("ignored", "span", None, 1)


def test_ignore_spans_reparenting(sentry_init, capture_items):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment") as span1:
        assert span1.sampled is True
        assert span1._parent_span_id is None

        with sentry_sdk.start_span(name="ignored") as span2:
            assert span2.sampled is False

            with sentry_sdk.start_span(name="child 1") as span3:
                assert span3.sampled is True
                assert span3._parent_span_id == span1.span_id

                with sentry_sdk.start_span(name="ignored") as span4:
                    assert span4.sampled is False

                    with sentry_sdk.start_span(name="child 2") as span5:
                        assert span5.sampled is True
                        assert span5._parent_span_id == span3.span_id

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 3
    (span5, span3, span1) = spans
    assert span1["name"] == "segment"
    assert span3["name"] == "child 1"
    assert span5["name"] == "child 2"
    assert span3["parent_span_id"] == span1["span_id"]
    assert span5["parent_span_id"] == span3["span_id"]


def test_ignored_spans_produce_client_report(
    sentry_init, capture_items, capture_record_lost_event_calls
):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=["ignored"],
    )

    items = capture_items("span")
    record_lost_event_calls = capture_record_lost_event_calls()

    with sentry_sdk.start_span(name="ignored"):
        with sentry_sdk.start_span(name="span1"):
            pass
        with sentry_sdk.start_span(name="span2"):
            pass

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert not spans

    # All three spans will be ignored since the segment is ignored
    assert record_lost_event_calls == [
        ("ignored", "span", None, 1),
        ("ignored", "span", None, 1),
        ("ignored", "span", None, 1),
    ]


@mock.patch("sentry_sdk.profiler.continuous_profiler.DEFAULT_SAMPLING_FREQUENCY", 21)
def test_segment_span_has_profiler_id(
    sentry_init, capture_items, capture_envelopes, teardown_profiling
):
    sentry_init(
        traces_sample_rate=1.0,
        profile_lifecycle="trace",
        profiler_mode="thread",
        profile_session_sample_rate=1.0,
        _experiments={
            "continuous_profiling_auto_start": True,
        },
    )
    items = capture_items("span")
    envelopes = capture_envelopes()

    with sentry_sdk.start_span(name="profiled segment"):
        time.sleep(0.1)

    sentry_sdk.flush()
    time.sleep(0.3)  # wait for profiler to flush

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert ATTRIBUTE.SENTRY_PROFILER_ID in spans[0]["attributes"]

    profile_chunks = [
        item
        for envelope in envelopes
        for item in envelope.items
        if item.type == "profile_chunk"
    ]
    assert len(profile_chunks) > 0


def test_segment_span_no_profiler_id_when_unsampled(
    sentry_init, capture_items, capture_envelopes, teardown_profiling
):
    sentry_init(
        traces_sample_rate=1.0,
        profile_lifecycle="trace",
        profiler_mode="thread",
        profile_session_sample_rate=0.0,
        _experiments={
            "continuous_profiling_auto_start": True,
        },
    )
    items = capture_items("span")
    envelopes = capture_envelopes()

    with sentry_sdk.start_span(name="segment"):
        time.sleep(0.05)

    sentry_sdk.flush()
    time.sleep(0.2)

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert ATTRIBUTE.SENTRY_PROFILER_ID not in spans[0]["attributes"]

    profile_chunks = [
        item
        for envelope in envelopes
        for item in envelope.items
        if item.type == "profile_chunk"
    ]
    assert len(profile_chunks) == 0


@mock.patch("sentry_sdk.profiler.continuous_profiler.DEFAULT_SAMPLING_FREQUENCY", 21)
def test_profile_stops_when_segment_ends(
    sentry_init, capture_envelopes, teardown_profiling
):
    sentry_init(
        traces_sample_rate=1.0,
        profile_lifecycle="trace",
        profiler_mode="thread",
        profile_session_sample_rate=1.0,
        _experiments={
            "continuous_profiling_auto_start": True,
        },
    )
    capture_envelopes()

    with sentry_sdk.start_span(name="segment") as span:
        time.sleep(0.1)
        assert span._continuous_profile is not None
        assert span._continuous_profile.active is True

    assert span._continuous_profile.active is False

    time.sleep(0.3)
    assert get_profiler_id() is None, "profiler should have stopped"


def test_default_attributes(sentry_init, capture_envelopes):
    sentry_init(
        server_name="test-server",
        release="1.0.0",
        dist="1.0",
        traces_sample_rate=1.0,
    )

    envelopes = capture_envelopes()

    with sentry_sdk.start_span(name="test"):
        ...

    sentry_sdk.flush()

    assert len(envelopes) == 1
    assert len(envelopes[0].items) == 1
    item = envelopes[0].items[0]

    assert item.type == "span"
    assert item.headers == {
        "type": "span",
        "item_count": 1,
        "content_type": "application/vnd.sentry.items.span.v2+json",
    }
    assert item.payload.json["items"][0]["attributes"] == {
        ATTRIBUTE.THREAD_ID: {"value": mock.ANY, "type": "string"},
        ATTRIBUTE.THREAD_NAME: {"value": "MainThread", "type": "string"},
        ATTRIBUTE.PROCESS_COMMAND_ARGS: {"value": mock.ANY, "type": "array"},
        ATTRIBUTE.SENTRY_SEGMENT_ID: {"value": mock.ANY, "type": "string"},
        ATTRIBUTE.SENTRY_SEGMENT_NAME: {"value": "test", "type": "string"},
        ATTRIBUTE.SENTRY_SDK_NAME: {"value": "sentry.python", "type": "string"},
        ATTRIBUTE.SENTRY_SDK_VERSION: {"value": mock.ANY, "type": "string"},
        ATTRIBUTE.SERVER_ADDRESS: {"value": "test-server", "type": "string"},
        ATTRIBUTE.SENTRY_ENVIRONMENT: {"value": "production", "type": "string"},
        ATTRIBUTE.SENTRY_PLATFORM: {"value": "python", "type": "string"},
        ATTRIBUTE.SENTRY_RELEASE: {"value": "1.0.0", "type": "string"},
        ATTRIBUTE.SENTRY_DIST: {"value": "1.0", "type": "string"},
        ATTRIBUTE.SENTRY_ORIGIN: {"value": "manual", "type": "string"},
        ATTRIBUTE.SENTRY_SDK_INTEGRATIONS: {"value": mock.ANY, "type": "array"},
        ATTRIBUTE.SENTRY_TRACE_LIFECYCLE: {"value": "stream", "type": "string"},
        ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE: {
            "value": "custom",
            "type": "string",
        },
        ATTRIBUTE.PROCESS_RUNTIME_NAME: {
            "type": "string",
            "value": mock.ANY,
        },
        ATTRIBUTE.PROCESS_RUNTIME_VERSION: {
            "type": "string",
            "value": mock.ANY,
        },
    }


@pytest.mark.parametrize(
    ("ignore_spans", "name", "attributes", "ignored"), IGNORE_SPANS_CASES
)
def test_ignore_spans_top_level(
    sentry_init, capture_items, ignore_spans, name, attributes, ignored
):
    sentry_init(
        traces_sample_rate=1.0,
        ignore_spans=ignore_spans,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name=name, attributes=attributes) as span:
        if ignored:
            assert span.sampled is False
            assert isinstance(span, NoOpSpan)
        else:
            assert span.sampled is True
            assert isinstance(span, Span)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    if ignored:
        assert len(spans) == 0
    else:
        assert len(spans) == 1
        (span,) = spans
        assert span["name"] == name


def test_lone_surrogates_in_span_name_are_replaced(sentry_init, capture_items):
    """Lone surrogates in span names are replaced in the span payload.

    Span attributes go through serialize_attribute, which already replaces
    lone surrogates; the name did not. json.dumps writes lone surrogates
    as escape sequences, which Relay rejects, dropping the whole span item.
    """
    sentry_init(traces_sample_rate=1.0)

    items = capture_items("span")

    with sentry_sdk.start_span(name="segment"):
        with sentry_sdk.start_span(name="bad\udcffname"):
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert len(spans) == 2
    child, segment = spans

    assert child["name"] == "bad\ufffdname"
    assert segment["name"] == "segment"
