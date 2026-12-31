import os
import threading
from unittest import mock

import kombu
import pytest
from celery import VERSION, Celery
from celery.bin import worker
from celery.exceptions import Ignore, Reject, Retry
from celery.signals import before_task_publish
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.celery import (
    CeleryIntegration,
    _wrap_task_run,
)
from sentry_sdk.integrations.celery.beat import _get_headers


@pytest.fixture
def init_celery(sentry_init, request):
    def inner(
        propagate_traces=True,
        backend="always_eager",
        monitor_beat_tasks=False,
        **kwargs,
    ):
        sentry_init(
            integrations=[
                CeleryIntegration(
                    propagate_traces=propagate_traces,
                    monitor_beat_tasks=monitor_beat_tasks,
                )
            ],
            **kwargs,
        )
        celery = Celery(__name__)

        if backend == "always_eager":
            if VERSION < (4,):
                celery.conf.CELERY_ALWAYS_EAGER = True
            else:
                celery.conf.task_always_eager = True
        elif backend == "redis":
            # broken on celery 3
            if VERSION < (4,):
                pytest.skip("Redis backend broken for some reason")

            celery.conf.worker_max_tasks_per_child = 1
            celery.conf.worker_concurrency = 1
            redis_url = f"redis://{os.environ.get('SENTRY_PYTHON_TEST_REDIS_HOST', '127.0.0.1')}:6379"
            celery.conf.broker_url = redis_url
            celery.conf.result_backend = redis_url
            celery.conf.task_always_eager = False

            # Once we drop celery 3 we can use the celery_worker fixture
            if VERSION < (5,):
                worker_fn = worker.worker(app=celery).run
            else:
                from celery.bin.base import CLIContext

                worker_fn = lambda: worker.worker(
                    obj=CLIContext(app=celery, no_color=True, workdir=".", quiet=False),
                    args=[],
                )

            worker_thread = threading.Thread(target=worker_fn)
            worker_thread.daemon = True
            worker_thread.start()
        else:
            raise ValueError(backend)

        return celery

    return inner


@pytest.fixture
def celery(init_celery):
    return init_celery()


@pytest.fixture(
    params=[
        lambda task, x, y: (
            task.delay(x, y),
            {"args": [x, y], "kwargs": {}},
        ),
        lambda task, x, y: (
            task.apply_async((x, y)),
            {"args": [x, y], "kwargs": {}},
        ),
        lambda task, x, y: (
            task.apply_async(args=(x, y)),
            {"args": [x, y], "kwargs": {}},
        ),
        lambda task, x, y: (
            task.apply_async(kwargs=dict(x=x, y=y)),
            {"args": [], "kwargs": {"x": x, "y": y}},
        ),
    ]
)
def celery_invocation(request):
    """
    Invokes a task in multiple ways Celery allows you to (testing our apply_async monkeypatch).

    Currently limited to a task signature of the form foo(x, y)
    """
    return request.param


def test_simple_with_performance(
    capture_items,
    init_celery,
    celery_invocation,
):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task(name="dummy_task")
    def dummy_task(x, y):
        foo = 42  # noqa
        return x / y

    items = capture_items("event", "span")

    with sentry_sdk.start_span(name="span") as span:
        celery_invocation(dummy_task, 1, 2)
        _, expected_context = celery_invocation(dummy_task, 1, 0)

    sentry_sdk.flush()

    error_event = next(item.payload for item in items if item.type == "event")

    assert error_event["contexts"]["trace"]["trace_id"] == span.trace_id
    assert error_event["contexts"]["trace"]["span_id"] != span.span_id

    assert error_event["transaction"] == "dummy_task"
    assert "celery_task_id" in error_event["tags"]
    assert error_event["extra"]["celery-job"] == dict(
        task_name="dummy_task", **expected_context
    )

    (exception,) = error_event["exception"]["values"]
    assert exception["type"] == "ZeroDivisionError"
    assert exception["mechanism"]["type"] == "celery"
    assert exception["stacktrace"]["frames"][0]["vars"]["foo"] == "42"


def test_simple_without_performance(capture_events, init_celery, celery_invocation):
    celery = init_celery(
        traces_sample_rate=None,
    )
    events = capture_events()

    @celery.task(name="dummy_task")
    def dummy_task(x, y):
        foo = 42  # noqa
        return x / y

    scope = sentry_sdk.get_isolation_scope()

    celery_invocation(dummy_task, 1, 2)
    _, expected_context = celery_invocation(dummy_task, 1, 0)

    (error_event,) = events

    assert (
        error_event["contexts"]["trace"]["trace_id"]
        == scope._propagation_context.trace_id
    )
    assert (
        error_event["contexts"]["trace"]["span_id"]
        != scope._propagation_context.span_id
    )
    assert error_event["transaction"] == "dummy_task"
    assert "celery_task_id" in error_event["tags"]
    assert error_event["extra"]["celery-job"] == dict(
        task_name="dummy_task", **expected_context
    )

    (exception,) = error_event["exception"]["values"]
    assert exception["type"] == "ZeroDivisionError"
    assert exception["mechanism"]["type"] == "celery"
    assert exception["stacktrace"]["frames"][0]["vars"]["foo"] == "42"


@pytest.mark.parametrize(
    "data_collection,expected_args,expected_kwargs",
    [
        pytest.param(
            {},
            "included",
            "included",
            id="data_collection_default",
        ),
        pytest.param(
            {"queues": True},
            "included",
            "included",
            id="data_collection_queues_on",
        ),
        pytest.param(
            {"queues": False},
            None,
            None,
            id="data_collection_queues_off",
        ),
    ],
)
@pytest.mark.parametrize(
    "invocation_style,task_args,task_kwargs",
    [
        pytest.param("positional", [1, 0], {}, id="positional_args"),
        pytest.param("keyword", [], {"x": 1, "y": 0}, id="keyword_args"),
    ],
)
def test_task_args_kwargs_data_collection(
    capture_items,
    init_celery,
    invocation_style,
    task_args,
    task_kwargs,
    data_collection,
    expected_args,
    expected_kwargs,
):
    celery = init_celery(data_collection=data_collection)

    @celery.task(name="dummy_task")
    def dummy_task(x, y):
        return x / y

    if invocation_style == "positional":
        invoke = lambda: dummy_task.apply_async((1, 0))
    else:
        invoke = lambda: dummy_task.apply_async(kwargs=dict(x=1, y=0))

    items = capture_items("event")
    invoke()
    sentry_sdk.flush()
    (error_event,) = (item.payload for item in items)

    celery_job = error_event["extra"]["celery-job"]

    if expected_args is None:
        assert "args" not in celery_job
        assert "kwargs" not in celery_job
    elif expected_args == "included":
        assert celery_job["args"] == task_args
        assert celery_job["kwargs"] == task_kwargs


@pytest.mark.parametrize("task_fails", [True, False], ids=["error", "success"])
def test_transaction_events(
    capture_items,
    init_celery,
    celery_invocation,
    task_fails,
):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task(name="dummy_task")
    def dummy_task(x, y):
        return x / y

    # XXX: For some reason the first call does not get instrumented properly.
    celery_invocation(dummy_task, 1, 1)
    sentry_sdk.flush()

    items = capture_items("event", "span")

    with sentry_sdk.start_span(name="submission") as span:
        celery_invocation(dummy_task, 1, 0 if task_fails else 1)

    sentry_sdk.flush()

    if task_fails:
        error_event = items.pop(0).payload
        assert error_event["contexts"]["trace"]["trace_id"] == span.trace_id
        assert error_event["exception"]["values"][0]["type"] == "ZeroDivisionError"

    process_span, execution_span, submit_span, submission_span = [
        item.payload for item in items
    ]

    assert execution_span["name"] == "dummy_task"
    assert execution_span["is_segment"] is True
    assert execution_span["attributes"][ATTRIBUTE.SENTRY_SEGMENT_NAME_SOURCE] == "task"
    assert execution_span["trace_id"] == span.trace_id
    if task_fails:
        assert execution_span["status"] == "error"
    else:
        assert execution_span["status"] == "ok"

    assert process_span["name"] == "dummy_task"
    assert process_span["trace_id"] == span.trace_id
    assert process_span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.QUEUE_PROCESS
    assert process_span["parent_span_id"] == execution_span["span_id"]

    assert submission_span["name"] == "submission"
    assert submission_span["is_segment"] is True

    assert submit_span["name"] == "dummy_task"
    assert submit_span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.QUEUE_PUBLISH
    assert submit_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.queue.celery"
    assert submit_span["parent_span_id"] == submission_span["span_id"] == span.span_id
    assert submit_span["trace_id"] == span.trace_id


def test_no_double_patching(celery):
    """Ensure that Celery tasks are only patched once to prevent stack overflows.

    We used to have a bug in the Celery integration where its monkeypatching
    was repeated for every task invocation, leading to stackoverflows.

    See https://github.com/getsentry/sentry-python/issues/265
    """

    @celery.task(name="dummy_task")
    def dummy_task():
        return 42

    # Initially, the task should not be marked as patched
    assert not hasattr(dummy_task, "_sentry_is_patched")

    # First invocation should trigger patching
    result1 = dummy_task.delay()
    assert result1.get() == 42
    assert getattr(dummy_task, "_sentry_is_patched", False) is True

    patched_run = dummy_task.run

    # Second invocation should not re-patch
    result2 = dummy_task.delay()
    assert result2.get() == 42
    assert dummy_task.run is patched_run
    assert getattr(dummy_task, "_sentry_is_patched", False) is True


def test_simple_no_propagation(capture_events, init_celery):
    celery = init_celery(propagate_traces=False)
    events = capture_events()

    @celery.task(name="dummy_task")
    def dummy_task():
        1 / 0

    with sentry_sdk.start_span(name="segment") as segment:
        dummy_task.delay()

    (event,) = events
    assert event["contexts"]["trace"]["trace_id"] != segment.trace_id
    assert event["transaction"] == "dummy_task"
    (exception,) = event["exception"]["values"]
    assert exception["type"] == "ZeroDivisionError"


def test_ignore_expected(capture_events, celery):
    events = capture_events()

    @celery.task(name="dummy_task", throws=(ZeroDivisionError,))
    def dummy_task(x, y):
        return x / y

    dummy_task.delay(1, 2)
    dummy_task.delay(1, 0)
    assert not events


@pytest.mark.xfail(
    (4, 2, 0) <= VERSION < (4, 4, 3),
    strict=True,
    reason="https://github.com/celery/celery/issues/4661",
)
def test_retry(celery, capture_events):
    events = capture_events()
    failures = [True, True, False]
    runs = []

    @celery.task(name="dummy_task", bind=True)
    def dummy_task(self):
        runs.append(1)
        try:
            if failures.pop(0):
                1 / 0
        except Exception as exc:
            self.retry(max_retries=2, exc=exc)

    dummy_task.delay()

    assert len(runs) == 3
    assert not events

    failures = [True, True, True]
    runs = []

    dummy_task.delay()

    assert len(runs) == 3
    (event,) = events
    exceptions = event["exception"]["values"]

    for e in exceptions:
        assert e["type"] == "ZeroDivisionError"


@pytest.mark.parametrize(
    "exception",
    [Retry, Ignore, Reject],
    ids=["retry", "ignore", "reject"],
)
def test_control_flow_exceptions_not_errors(init_celery, capture_items, exception):
    celery = init_celery(traces_sample_rate=1.0)
    should_raise = [False]

    @celery.task(name="dummy_task")
    def dummy_task():
        if should_raise[0]:
            raise exception()

    # XXX: For some reason the first call does not get instrumented properly.
    dummy_task.delay()
    sentry_sdk.flush()

    items = capture_items("event", "span")
    should_raise[0] = True

    dummy_task.delay()
    sentry_sdk.flush()

    assert not [item for item in items if item.type == "event"]

    process_span, execution_span = [item.payload for item in items]
    assert process_span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.QUEUE_PROCESS
    assert process_span["status"] == "ok"
    assert execution_span["is_segment"] is True
    assert execution_span["status"] == "ok"


@pytest.mark.forked
@pytest.mark.parametrize("newrelic_order", ["sentry_first", "sentry_last"])
def test_newrelic_interference(init_celery, newrelic_order, celery_invocation):
    def instrument_newrelic():
        try:
            # older newrelic versions
            import celery.app.trace as celery_trace_module
            from newrelic.hooks.application_celery import (
                instrument_celery_execute_trace,
            )

            assert hasattr(celery_trace_module, "build_tracer")
            instrument_celery_execute_trace(celery_trace_module)

        except ImportError:
            # newer newrelic versions
            import celery.app as celery_app_module
            from newrelic.hooks.application_celery import instrument_celery_app_base

            assert hasattr(celery_app_module, "Celery")
            assert hasattr(celery_app_module.Celery, "send_task")
            instrument_celery_app_base(celery_app_module)

    if newrelic_order == "sentry_first":
        celery = init_celery()
        instrument_newrelic()
    elif newrelic_order == "sentry_last":
        instrument_newrelic()
        celery = init_celery()
    else:
        raise ValueError(newrelic_order)

    @celery.task(name="dummy_task", bind=True)
    def dummy_task(self, x, y):
        return x / y

    assert dummy_task.apply(kwargs={"x": 1, "y": 1}).wait() == 1
    assert celery_invocation(dummy_task, 1, 1)[0].wait() == 1


def test_traces_sampler_gets_task_info_in_sampling_context(
    init_celery,
    celery_invocation,
    DictionaryContaining,
):
    traces_sampler = mock.Mock(return_value=1.0)
    celery = init_celery(traces_sampler=traces_sampler)

    @celery.task(name="dog_walk")
    def walk_dogs(x, y):
        dogs, route = x
        num_loops = y
        return dogs, route, num_loops

    _, args_kwargs = celery_invocation(
        walk_dogs, [["Maisey", "Charlie", "Bodhi", "Cory"], "Dog park round trip"], 1
    )

    traces_sampler.assert_any_call(
        # depending on the iteration of celery_invocation, the data might be
        # passed as args or as kwargs, so make this generic
        DictionaryContaining({"celery_job": dict(task="dog_walk", **args_kwargs)})
    )


def test_abstract_task(init_celery, capture_events, celery, celery_invocation):
    init_celery()

    events = capture_events()

    class AbstractTask(celery.Task):
        abstract = True

        def __call__(self, *args, **kwargs):
            try:
                return self.run(*args, **kwargs)
            except ZeroDivisionError:
                return None

    @celery.task(name="dummy_task", base=AbstractTask)
    def dummy_task(x, y):
        return x / y

    with sentry_sdk.start_span(name="task"):
        celery_invocation(dummy_task, 1, 0)

    assert not events


def test_task_headers(celery):
    """
    Test that the headers set in the Celery Beat auto-instrumentation are passed to the celery signal handlers
    """
    sentry_crons_setup = {
        "sentry-monitor-slug": "some-slug",
        "sentry-monitor-config": {"some": "config"},
        "sentry-monitor-check-in-id": "123abc",
    }

    @celery.task(name="dummy_task", bind=True)
    def dummy_task(self, x, y):
        return _get_headers(self)

    # This is how the Celery Beat auto-instrumentation starts a task
    # in the monkey patched version of `apply_async`
    # in `sentry_sdk/integrations/celery.py::_wrap_apply_async()`
    result = dummy_task.apply_async(args=(1, 0), headers=sentry_crons_setup)

    expected_headers = sentry_crons_setup.copy()
    # Newly added headers
    expected_headers["sentry-trace"] = mock.ANY
    expected_headers["baggage"] = mock.ANY
    expected_headers["sentry-task-enqueued-time"] = mock.ANY

    assert result.get() == expected_headers


def test_baggage_propagation(init_celery):
    celery = init_celery(traces_sample_rate=1.0, release="abcdef")

    @celery.task(name="dummy_task", bind=True)
    def dummy_task(self, x, y):
        return _get_headers(self)

    # patch random.randrange to return a predictable sample_rand value
    with mock.patch("sentry_sdk.tracing_utils.Random.randrange", return_value=500000):
        with sentry_sdk.start_span(name="segment") as segment:
            result = dummy_task.apply_async(
                args=(1, 0),
                headers={"baggage": "custom=value"},
            ).get()

            assert sorted(result["baggage"].split(",")) == sorted(
                [
                    "sentry-release=abcdef",
                    "sentry-trace_id={}".format(segment.trace_id),
                    "sentry-environment=production",
                    "sentry-sample_rand=0.500000",
                    "sentry-sample_rate=1.0",
                    "sentry-sampled=true",
                    "custom=value",
                    "sentry-transaction=segment",
                ]
            )


def test_sentry_propagate_traces_override(init_celery):
    """
    Test if the `sentry-propagate-traces` header given to `apply_async`
    overrides the `propagate_traces` parameter in the integration constructor.
    """
    celery = init_celery(
        propagate_traces=True,
        traces_sample_rate=1.0,
        release="abcdef",
    )

    @celery.task(name="dummy_task", bind=True)
    def dummy_task(self, message):
        trace_id = sentry_sdk.get_current_span().trace_id
        return trace_id

    with sentry_sdk.start_span(name="parent") as span:
        parent_trace_id = span.trace_id

        # should propagate trace
        task_trace_id = dummy_task.apply_async(
            args=("some message",),
        ).get()
        assert parent_trace_id == task_trace_id

        # should NOT propagate trace
        task_trace_id = dummy_task.apply_async(
            args=("another message",),
            headers={"sentry-propagate-traces": False},
        ).get()
        assert parent_trace_id != task_trace_id


@pytest.mark.parametrize("propagate_traces", [True, False])
def test_sentry_propagate_traces_override_when_published(init_celery, propagate_traces):
    """
    `apply_async` publishes through `Celery.send_task`, which eager tasks skip.
    Both are patched, and both must respect the `sentry-propagate-traces` header.
    """
    celery = init_celery(propagate_traces=not propagate_traces, traces_sample_rate=1.0)
    celery.conf.task_always_eager = False
    celery.conf.broker_url = "memory://"

    @celery.task(name="dummy_task")
    def dummy_task(): ...

    published = []

    def on_publish(headers, **kwargs):
        published.append(headers)

    user_headers = {"sentry-propagate-traces": propagate_traces, "custom": "value"}

    before_task_publish.connect(on_publish)
    try:
        with sentry_sdk.start_span(name="parent") as span:
            dummy_task.apply_async(headers=user_headers)
    finally:
        before_task_publish.disconnect(on_publish)

    (headers,) = published
    assert headers["custom"] == "value"
    assert "sentry-propagate-traces" not in headers
    if propagate_traces:
        assert headers["sentry-trace"].startswith(span.trace_id)
    else:
        assert "sentry-trace" not in headers
        assert "baggage" not in headers

    # The caller may reuse the same headers for another task.
    assert user_headers == {
        "sentry-propagate-traces": propagate_traces,
        "custom": "value",
    }


def test_apply_async_manually_span(sentry_init):
    sentry_init(
        integrations=[CeleryIntegration()],
    )

    def dummy_function(*args, **kwargs):
        headers = kwargs.get("headers")
        assert "sentry-trace" in headers
        assert "baggage" in headers

    wrapped = _wrap_task_run(dummy_function)
    wrapped(mock.MagicMock(), (), headers={})


def test_apply_async_no_args(init_celery):
    celery = init_celery()

    @celery.task
    def example_task():
        return "success"

    try:
        result = example_task.apply_async(None, {})
    except TypeError:
        pytest.fail("Calling `apply_async` without arguments raised a TypeError")

    assert result.get() == "success"


@pytest.mark.parametrize("routing_key", ("celery", "custom"))
@mock.patch("celery.app.task.Task.request")
def test_messaging_destination_name_default_exchange(
    mock_request,
    routing_key,
    init_celery,
    capture_items,
):
    celery_app = init_celery(
        traces_sample_rate=1.0,
    )
    mock_request.delivery_info = {"routing_key": routing_key, "exchange": ""}

    @celery_app.task()
    def task(): ...

    items = capture_items("span")
    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert (
        process_span.payload["attributes"][ATTRIBUTE.MESSAGING_DESTINATION_NAME]
        == routing_key
    )


@mock.patch("celery.app.task.Task.request")
def test_messaging_destination_name_nondefault_exchange(
    mock_request, init_celery, capture_items
):
    """
    Currently, we only capture the routing key as the messaging.destination.name when
    we are using the default exchange (""). This is because the default exchange ensures
    that the routing key is the queue name. Other exchanges may not guarantee this
    behavior.
    """
    celery_app = init_celery(
        traces_sample_rate=1.0,
    )
    mock_request.delivery_info = {"routing_key": "celery", "exchange": "custom"}

    @celery_app.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert (
        ATTRIBUTE.MESSAGING_DESTINATION_NAME not in process_span.payload["attributes"]
    )


def test_messaging_id(init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task
    def example_task(): ...

    items = capture_items("span")

    example_task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert ATTRIBUTE.MESSAGING_MESSAGE_ID in process_span.payload["attributes"]


def test_retry_count_zero(init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert (
        process_span.payload["attributes"][ATTRIBUTE.MESSAGING_MESSAGE_RETRY_COUNT] == 0
    )


@mock.patch("celery.app.task.Task.request")
def test_retry_count_nonzero(mock_request, init_celery, capture_items):
    mock_request.retries = 3

    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert (
        process_span.payload["attributes"][ATTRIBUTE.MESSAGING_MESSAGE_RETRY_COUNT] == 3
    )


@pytest.mark.parametrize("system", ("redis", "amqp"))
def test_messaging_system(system, init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    # Does not need to be a real URL, since we use always eager
    celery.conf.broker_url = f"{system}://example.com"

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert process_span.payload["attributes"][ATTRIBUTE.MESSAGING_SYSTEM] == system


@pytest.mark.parametrize("system", ("amqp", "redis"))
def test_producer_span_data(system, monkeypatch, sentry_init, capture_items):
    old_publish = kombu.messaging.Producer._publish

    def publish(*args, **kwargs):
        pass

    monkeypatch.setattr(kombu.messaging.Producer, "_publish", publish)

    sentry_init(
        integrations=[CeleryIntegration()],
        traces_sample_rate=1.0,
    )
    celery = Celery(__name__, broker=f"{system}://example.com")

    @celery.task()
    def task(): ...

    items = capture_items("span")

    with sentry_sdk.start_span(name="producer test"):
        task.apply_async()

    sentry_sdk.flush()

    span_items = [item.payload for item in items]
    publish_span = next(
        s
        for s in span_items
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.QUEUE_PUBLISH
    )

    assert publish_span["attributes"][ATTRIBUTE.MESSAGING_SYSTEM] == system
    assert publish_span["attributes"][ATTRIBUTE.MESSAGING_DESTINATION_NAME] == "celery"
    assert ATTRIBUTE.MESSAGING_MESSAGE_ID in publish_span["attributes"]
    assert publish_span["attributes"][ATTRIBUTE.MESSAGING_MESSAGE_RETRY_COUNT] == 0

    monkeypatch.setattr(kombu.messaging.Producer, "_publish", old_publish)


def test_receive_latency(init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, _execution_span = items
    assert (
        ATTRIBUTE.MESSAGING_MESSAGE_RECEIVE_LATENCY
        in process_span.payload["attributes"]
    )
    assert (
        process_span.payload["attributes"][ATTRIBUTE.MESSAGING_MESSAGE_RECEIVE_LATENCY]
        > 0
    )


def tests_span_origin_consumer(init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
    )
    celery.conf.broker_url = "redis://example.com"

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    process_span, execution_span = items
    assert (
        execution_span.payload["attributes"][ATTRIBUTE.SENTRY_ORIGIN]
        == "auto.queue.celery"
    )
    assert (
        process_span.payload["attributes"][ATTRIBUTE.SENTRY_ORIGIN]
        == "auto.queue.celery"
    )


def tests_span_origin_producer(monkeypatch, sentry_init, capture_items):
    old_publish = kombu.messaging.Producer._publish

    def publish(*args, **kwargs):
        pass

    monkeypatch.setattr(kombu.messaging.Producer, "_publish", publish)

    sentry_init(
        integrations=[CeleryIntegration()],
        traces_sample_rate=1.0,
    )
    celery = Celery(__name__, broker="redis://example.com")

    @celery.task()
    def task(): ...

    items = capture_items("span")

    with sentry_sdk.start_span(name="custom parent"):
        task.apply_async()

    sentry_sdk.flush()

    parent = items.pop(-1).payload
    assert parent["name"] == "custom parent"
    assert parent["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    for item in items:
        assert (
            item.payload["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.queue.celery"
        )

    monkeypatch.setattr(kombu.messaging.Producer, "_publish", old_publish)


@pytest.mark.forked
@mock.patch("celery.Celery.send_task")
def test_send_task_wrapped(
    patched_send_task,
    sentry_init,
    capture_items,
    reset_integrations,
):
    sentry_init(
        integrations=[CeleryIntegration()],
        traces_sample_rate=1.0,
    )
    celery = Celery(__name__, broker="redis://example.com")

    items = capture_items("span")
    with sentry_sdk.start_span(name="custom parent") as outer_span:
        celery.send_task("very_creative_task_name", args=(1, 2), kwargs={"foo": "bar"})

    sentry_sdk.flush()

    (call,) = patched_send_task.call_args_list  # We should have exactly one call
    (args, kwargs) = call

    assert args == (celery, "very_creative_task_name")
    assert kwargs["args"] == (1, 2)
    assert kwargs["kwargs"] == {"foo": "bar"}
    assert set(kwargs["headers"].keys()) == {
        "sentry-task-enqueued-time",
        "sentry-trace",
        "baggage",
        "headers",
    }
    assert set(kwargs["headers"]["headers"].keys()) == {
        "sentry-trace",
        "baggage",
        "sentry-task-enqueued-time",
    }
    assert (
        kwargs["headers"]["sentry-trace"]
        == kwargs["headers"]["headers"]["sentry-trace"]
    )

    submit_span, outer = [item.payload for item in items]

    assert outer["name"] == "custom parent"
    assert outer["is_segment"] is True

    assert submit_span["name"] == "very_creative_task_name"
    assert submit_span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.QUEUE_PUBLISH
    assert submit_span["trace_id"] == outer_span.trace_id
    assert submit_span["trace_id"] == kwargs["headers"]["sentry-trace"].split("-")[0]


def test_user_custom_headers_accessible_in_task(init_celery):
    """
    Regression test for https://github.com/getsentry/sentry-python/issues/5566

    User-provided custom headers passed to apply_async() must be accessible
    via task.request.headers on the worker side.
    """
    celery = init_celery(
        traces_sample_rate=1.0,
    )

    @celery.task(name="custom_headers_task", bind=True)
    def custom_headers_task(self):
        return dict(self.request.headers or {})

    custom_headers = {
        "my_custom_key": "my_value",
        "correlation_id": "abc-123",
        "tenant_id": "tenant-42",
    }

    with sentry_sdk.start_span(name="test"):
        result = custom_headers_task.apply_async(headers=custom_headers)

    received_headers = result.get()
    for key, value in custom_headers.items():
        assert received_headers.get(key) == value, (
            f"Custom header {key!r} not found in task.request.headers"
        )


@pytest.mark.skip(reason="placeholder so that forked test does not come last")
def test_placeholder():
    """Forked tests must not come last in the module.
    See https://github.com/pytest-dev/pytest-forked/issues/67#issuecomment-1964718720.
    """
    pass


def test_ignore_spans_consumer_attributes(init_celery, capture_items):
    celery = init_celery(
        traces_sample_rate=1.0,
        ignore_spans=[
            {
                "attributes": {
                    ATTRIBUTE.SENTRY_OP: OP.QUEUE_PROCESS,
                    ATTRIBUTE.MESSAGING_SYSTEM: "redis",
                }
            }
        ],
    )

    # Does not need to be a real URL, since we use always eager
    celery.conf.broker_url = "redis://example.com"

    @celery.task()
    def task(): ...

    items = capture_items("span")

    task.apply_async()

    sentry_sdk.flush()

    # Only the task's segment span is left, the queue.process span inside it
    # is ignored
    (segment_span,) = [item.payload for item in items]
    assert segment_span["is_segment"] is True


def test_ignore_spans_producer_attributes(monkeypatch, sentry_init, capture_items):
    monkeypatch.setattr(kombu.messaging.Producer, "_publish", lambda *a, **kw: None)

    sentry_init(
        integrations=[CeleryIntegration()],
        traces_sample_rate=1.0,
        ignore_spans=[
            {"attributes": {ATTRIBUTE.MESSAGING_DESTINATION_NAME: "celery"}},
        ],
    )
    celery = Celery(__name__, broker="redis://example.com")

    @celery.task()
    def task(): ...

    items = capture_items("span")

    with sentry_sdk.start_span(name="producer test"):
        task.apply_async()

    sentry_sdk.flush()

    spans = [item.payload for item in items]
    assert any(span["name"] == "producer test" for span in spans)
    assert not any(
        span["attributes"].get(ATTRIBUTE.MESSAGING_DESTINATION_NAME) == "celery"
        for span in spans
    )
