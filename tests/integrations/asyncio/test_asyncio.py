import asyncio
import inspect
import sys
from unittest.mock import MagicMock, Mock, patch

if sys.version_info >= (3, 8):
    from unittest.mock import AsyncMock

import pytest
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.asyncio import (
    AsyncioIntegration,
    enable_asyncio_integration,
    patch_asyncio,
)

try:
    from contextvars import Context, ContextVar, copy_context
except ImportError:
    pass  # All tests will be skipped with incompatible versions


minimum_python_38 = pytest.mark.skipif(
    sys.version_info < (3, 8), reason="Asyncio tests need Python >= 3.8"
)


minimum_python_39 = pytest.mark.skipif(
    sys.version_info < (3, 9), reason="Test requires Python >= 3.9"
)


minimum_python_311 = pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="Asyncio task context parameter was introduced in Python 3.11",
)


minimum_python_312 = pytest.mark.skipif(
    sys.version_info < (3, 12),
    reason="Eager task factories were introduced in Python 3.12",
)


async def foo():
    await asyncio.sleep(0.01)


async def bar():
    await asyncio.sleep(0.01)


async def boom():
    1 / 0


def get_sentry_task_factory(mock_get_running_loop):
    """
    Patches (mocked) asyncio and gets the sentry_task_factory.
    """
    mock_loop = mock_get_running_loop.return_value
    patch_asyncio()
    patched_factory = mock_loop.set_task_factory.call_args[0][0]

    return patched_factory


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_create_task(
    sentry_init,
    capture_items,
):
    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration()],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(
        name="not so important", attributes={ATTRIBUTE.SENTRY_OP: "root"}
    ):
        foo_task = asyncio.create_task(foo())
        bar_task = asyncio.create_task(bar())

        if hasattr(foo_task.get_coro(), "__name__"):
            assert foo_task.get_coro().__name__ == "foo"
        if hasattr(bar_task.get_coro(), "__name__"):
            assert bar_task.get_coro().__name__ == "bar"

        tasks = [foo_task, bar_task]

        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)

    sentry_sdk.flush()

    segment = items.pop().payload

    assert segment["is_segment"] is True
    assert segment["name"] == "not so important"
    assert segment["attributes"][ATTRIBUTE.SENTRY_OP] == "root"

    spans = [item.payload for item in items]
    assert len(spans) == 2

    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert spans[0]["name"] == "foo"
    assert spans[0]["parent_span_id"] == segment["span_id"]

    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert spans[1]["name"] == "bar"
    assert spans[1]["parent_span_id"] == segment["span_id"]


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_gather(
    sentry_init,
    capture_items,
):
    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration()],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(
        name="not so important", attributes={ATTRIBUTE.SENTRY_OP: "root"}
    ):
        await asyncio.gather(foo(), bar(), return_exceptions=True)

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["name"] == "not so important"
    assert segment["attributes"][ATTRIBUTE.SENTRY_OP] == "root"

    spans = [item.payload for item in items]
    assert len(spans) == 2

    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert spans[0]["name"] == "foo"
    assert spans[0]["parent_span_id"] == segment["span_id"]

    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert spans[1]["name"] == "bar"
    assert spans[1]["parent_span_id"] == segment["span_id"]


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_exception(
    sentry_init,
    capture_events,
):
    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration()],
    )

    events = capture_events()

    with sentry_sdk.start_span(name="test_exception", parent_span=None):
        with sentry_sdk.start_span(name="not so important"):
            tasks = [asyncio.create_task(boom()), asyncio.create_task(bar())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)

    sentry_sdk.flush()

    (error_event,) = events

    assert error_event["transaction"] == "test_exception"
    assert error_event["contexts"]["trace"]["op"] == "function"
    assert error_event["exception"]["values"][0]["type"] == "ZeroDivisionError"
    assert error_event["exception"]["values"][0]["value"] == "division by zero"
    assert error_event["exception"]["values"][0]["mechanism"]["handled"] is False
    assert error_event["exception"]["values"][0]["mechanism"]["type"] == "asyncio"


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_task_result(sentry_init):
    sentry_init(
        integrations=[AsyncioIntegration()],
    )

    async def add(a, b):
        return a + b

    result = await asyncio.create_task(add(1, 2))
    assert result == 3, result


@minimum_python_311
@pytest.mark.asyncio(loop_scope="module")
async def test_task_with_context(sentry_init):
    """
    Integration test to ensure working context parameter in Python 3.11+
    """
    sentry_init(
        integrations=[AsyncioIntegration()],
    )

    var = ContextVar("var")
    var.set("original value")

    async def change_value():
        var.set("changed value")

    async def retrieve_value():
        return var.get()

    # Create a context and run both tasks within the context
    ctx = Context()
    async with asyncio.TaskGroup() as tg:
        tg.create_task(change_value(), context=ctx)
        retrieve_task = tg.create_task(retrieve_value(), context=ctx)

    assert retrieve_task.result() == "changed value"


@minimum_python_38
@patch("asyncio.get_running_loop")
def test_patch_asyncio(mock_get_running_loop):
    """
    Test that the patch_asyncio function will patch the task factory.
    """
    mock_loop = mock_get_running_loop.return_value
    mock_loop.get_task_factory.return_value._is_sentry_task_factory = False

    patch_asyncio()

    assert mock_loop.set_task_factory.called

    set_task_factory_args, _ = mock_loop.set_task_factory.call_args
    assert len(set_task_factory_args) == 1

    sentry_task_factory, *_ = set_task_factory_args
    assert callable(sentry_task_factory)


@minimum_python_38
@patch("asyncio.get_running_loop")
@patch("sentry_sdk.integrations.asyncio.Task")
def test_sentry_task_factory_no_factory(MockTask, mock_get_running_loop):
    mock_loop = mock_get_running_loop.return_value
    mock_coro = MagicMock()

    # Set the original task factory to None
    mock_loop.get_task_factory.return_value = None

    # Retrieve sentry task factory (since it is an inner function within patch_asyncio)
    sentry_task_factory = get_sentry_task_factory(mock_get_running_loop)

    # The call we are testing
    ret_val = sentry_task_factory(mock_loop, mock_coro)

    assert MockTask.called
    assert ret_val == MockTask.return_value

    task_args, task_kwargs = MockTask.call_args
    assert len(task_args) == 1

    coro_param, *_ = task_args
    assert inspect.iscoroutine(coro_param)
    coro_param.close()

    assert "loop" in task_kwargs
    assert task_kwargs["loop"] == mock_loop


@minimum_python_38
@patch("asyncio.get_running_loop")
def test_sentry_task_factory_with_factory(mock_get_running_loop):
    mock_loop = mock_get_running_loop.return_value
    mock_coro = MagicMock()

    # The original task factory will be mocked out here, let's retrieve the value for later
    orig_task_factory = mock_loop.get_task_factory.return_value
    orig_task_factory._is_sentry_task_factory = False

    # Retrieve sentry task factory (since it is an inner function within patch_asyncio)
    sentry_task_factory = get_sentry_task_factory(mock_get_running_loop)

    # The call we are testing
    ret_val = sentry_task_factory(mock_loop, mock_coro)

    assert orig_task_factory.called
    assert ret_val == orig_task_factory.return_value

    task_factory_args, _ = orig_task_factory.call_args
    assert len(task_factory_args) == 2

    loop_arg, coro_arg = task_factory_args
    assert loop_arg == mock_loop
    assert inspect.iscoroutine(coro_arg)
    coro_arg.close()


@minimum_python_311
@patch("asyncio.get_running_loop")
@patch("sentry_sdk.integrations.asyncio.Task")
def test_sentry_task_factory_context_no_factory(
    MockTask,
    mock_get_running_loop,
):
    mock_loop = mock_get_running_loop.return_value
    mock_coro = MagicMock()
    mock_context = MagicMock()

    # Set the original task factory to None
    mock_loop.get_task_factory.return_value = None

    # Retrieve sentry task factory (since it is an inner function within patch_asyncio)
    sentry_task_factory = get_sentry_task_factory(mock_get_running_loop)

    # The call we are testing
    ret_val = sentry_task_factory(mock_loop, mock_coro, context=mock_context)

    assert MockTask.called
    assert ret_val == MockTask.return_value

    task_args, task_kwargs = MockTask.call_args
    assert len(task_args) == 1

    coro_param, *_ = task_args
    assert inspect.iscoroutine(coro_param)
    coro_param.close()

    assert "loop" in task_kwargs
    assert task_kwargs["loop"] == mock_loop
    assert "context" in task_kwargs
    assert task_kwargs["context"] == mock_context


@minimum_python_311
@patch("asyncio.get_running_loop")
def test_sentry_task_factory_context_with_factory(mock_get_running_loop):
    mock_loop = mock_get_running_loop.return_value
    mock_coro = MagicMock()
    mock_context = MagicMock()

    # The original task factory will be mocked out here, let's retrieve the value for later
    orig_task_factory = mock_loop.get_task_factory.return_value
    orig_task_factory._is_sentry_task_factory = False

    # Retrieve sentry task factory (since it is an inner function within patch_asyncio)
    sentry_task_factory = get_sentry_task_factory(mock_get_running_loop)

    # The call we are testing
    ret_val = sentry_task_factory(mock_loop, mock_coro, context=mock_context)

    assert orig_task_factory.called
    assert ret_val == orig_task_factory.return_value

    task_factory_args, task_factory_kwargs = orig_task_factory.call_args
    assert len(task_factory_args) == 2

    loop_arg, coro_arg = task_factory_args
    assert loop_arg == mock_loop
    assert inspect.iscoroutine(coro_arg)
    coro_arg.close()

    assert "context" in task_factory_kwargs
    assert task_factory_kwargs["context"] == mock_context


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_span_origin(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[AsyncioIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="something"):
        tasks = [
            asyncio.create_task(foo()),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.function.asyncio"


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_task_span_parent_is_span_current_at_create_task(
    sentry_init,
    capture_items,
):
    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration()],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="request"):
        task = asyncio.create_task(foo())

        # The task first runs inside another span.
        with sentry_sdk.start_span(name="db.query"):
            await task

    sentry_sdk.flush()

    spans = {item.payload["name"]: item.payload for item in items}
    assert spans["foo"]["parent_span_id"] == spans["request"]["span_id"]


@minimum_python_38
@pytest.mark.asyncio(loop_scope="module")
async def test_task_span_parent_ended_before_task_runs(
    sentry_init,
    capture_items,
):
    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration()],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="request"):
        task = asyncio.create_task(foo())

    # The task first runs after its parent has ended.
    await task

    sentry_sdk.flush()

    spans = {item.payload["name"]: item.payload for item in items}
    assert set(spans) == {"request", "foo"}
    assert spans["foo"]["parent_span_id"] == spans["request"]["span_id"]
    assert spans["foo"]["trace_id"] == spans["request"]["trace_id"]


@minimum_python_311
@pytest.mark.parametrize("context_entered", [False, True])
@pytest.mark.asyncio(loop_scope="module")
async def test_task_scope_forked_from_context_at_create_task(
    sentry_init,
    capture_events,
    context_entered,
):
    sentry_init(
        integrations=[AsyncioIntegration()],
    )

    events = capture_events()

    async def capture():
        sentry_sdk.capture_message("task")

    with sentry_sdk.new_scope() as context_scope:
        context_scope.set_tag("source", "context")
        ctx = copy_context()

    sentry_sdk.get_current_scope().set_tag("source", "caller")

    if context_entered:
        task = ctx.run(asyncio.create_task, capture(), context=ctx)
    else:
        task = asyncio.create_task(capture(), context=ctx)

    context_scope.set_tag("source", "changed")
    await task

    (event,) = events
    assert event["tags"] == {"source": "context"}


@minimum_python_38
@pytest.mark.asyncio
async def test_task_spans_false(
    sentry_init,
    capture_items,
    uninstall_integration,
):
    uninstall_integration("asyncio")

    sentry_init(
        traces_sample_rate=1.0,
        integrations=[AsyncioIntegration(task_spans=False)],
    )

    items = capture_items("span")

    with sentry_sdk.start_span(name="test_no_spans"):
        tasks = [asyncio.create_task(foo()), asyncio.create_task(bar())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["name"] == "test_no_spans"

    spans = [item.payload for item in items]
    assert len(spans) == 0


@minimum_python_38
@pytest.mark.asyncio
async def test_enable_asyncio_integration_with_task_spans_false(
    sentry_init,
    capture_items,
    uninstall_integration,
):
    """
    Test that enable_asyncio_integration() helper works with task_spans=False.
    """
    uninstall_integration("asyncio")

    sentry_init(
        traces_sample_rate=1.0,
    )

    assert "asyncio" not in sentry_sdk.get_client().integrations

    enable_asyncio_integration(task_spans=False)

    assert "asyncio" in sentry_sdk.get_client().integrations
    assert sentry_sdk.get_client().integrations["asyncio"].task_spans is False

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        await asyncio.create_task(foo())

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True

    spans = [item.payload for item in items]
    assert len(spans) == 0


@minimum_python_38
@pytest.mark.asyncio
async def test_delayed_enable_integration(
    sentry_init,
    capture_items,
):
    sentry_init(
        traces_sample_rate=1.0,
    )

    assert "asyncio" not in sentry_sdk.get_client().integrations

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        await asyncio.create_task(foo())

    sentry_sdk.flush()

    assert len(items) == 1
    assert items[0].payload.get("is_segment") is True

    items.clear()

    enable_asyncio_integration()

    assert "asyncio" in sentry_sdk.get_client().integrations

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        await asyncio.create_task(foo())

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.function.asyncio"


@minimum_python_38
@pytest.mark.asyncio
async def test_delayed_enable_integration_with_options(sentry_init):
    sentry_init(
        traces_sample_rate=1.0,
    )

    assert "asyncio" not in sentry_sdk.get_client().integrations

    mock_init = MagicMock(return_value=None)
    mock_setup_once = MagicMock()
    with patch(
        "sentry_sdk.integrations.asyncio.AsyncioIntegration.__init__", mock_init
    ):
        with patch(
            "sentry_sdk.integrations.asyncio.AsyncioIntegration.setup_once",
            mock_setup_once,
        ):
            enable_asyncio_integration("arg", kwarg="kwarg")

    assert "asyncio" in sentry_sdk.get_client().integrations
    mock_init.assert_called_once_with("arg", kwarg="kwarg")
    mock_setup_once.assert_called_once()


@minimum_python_38
@pytest.mark.asyncio
async def test_delayed_enable_enabled_integration(sentry_init, uninstall_integration):
    # Ensure asyncio integration is not already installed from previous tests
    uninstall_integration("asyncio")

    integration = AsyncioIntegration()
    sentry_init(
        integrations=[integration],
        traces_sample_rate=1.0,
    )

    assert "asyncio" in sentry_sdk.get_client().integrations

    # Get the task factory after initial setup - it should be Sentry's
    loop = asyncio.get_running_loop()
    task_factory_before = loop.get_task_factory()
    assert getattr(task_factory_before, "_is_sentry_task_factory", False) is True

    enable_asyncio_integration()

    assert "asyncio" in sentry_sdk.get_client().integrations

    # The task factory should be the same (loop not re-patched)
    task_factory_after = loop.get_task_factory()
    assert task_factory_before is task_factory_after


@minimum_python_38
@pytest.mark.asyncio
async def test_delayed_enable_integration_after_disabling(
    sentry_init,
    capture_items,
):
    sentry_init(
        disabled_integrations=[AsyncioIntegration()],
        traces_sample_rate=1.0,
    )

    assert "asyncio" not in sentry_sdk.get_client().integrations

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        await asyncio.create_task(foo())

    sentry_sdk.flush()

    assert len(items) == 1
    assert items[0].payload.get("is_segment") is True

    items.clear()

    enable_asyncio_integration()

    assert "asyncio" in sentry_sdk.get_client().integrations

    items = capture_items("span")

    with sentry_sdk.start_span(name="test"):
        await asyncio.create_task(foo())

    sentry_sdk.flush()

    segment = items.pop().payload
    assert segment["is_segment"] is True

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert spans[0]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.function.asyncio"


@minimum_python_39
@pytest.mark.asyncio(loop_scope="module")
async def test_internal_tasks_not_wrapped(
    sentry_init,
    capture_items,
):
    from sentry_sdk.utils import mark_sentry_task_internal

    sentry_init(
        integrations=[AsyncioIntegration()],
        traces_sample_rate=1.0,
    )

    async def user_task():
        await asyncio.sleep(0.01)
        return "user_result"

    async def internal_task():
        await asyncio.sleep(0.01)
        return "internal_result"

    items = capture_items("span")

    with sentry_sdk.start_span(name="test_streamed_span"):
        user_task_obj = asyncio.create_task(user_task())

        with mark_sentry_task_internal():
            internal_task_obj = asyncio.create_task(internal_task())

        user_result = await user_task_obj
        internal_result = await internal_task_obj

    assert user_result == "user_result"
    assert internal_result == "internal_result"

    sentry_sdk.flush()

    assert len(items) == 2

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["name"] == "test_streamed_span"

    spans = [item.payload for item in items]
    assert len(spans) == 1
    assert spans[0]["name"].endswith("user_task")


@minimum_python_38
def test_loop_close_patching(sentry_init):
    sentry_init(
        integrations=[AsyncioIntegration()],
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        with patch("asyncio.get_running_loop", return_value=loop):
            assert not hasattr(loop, "_sentry_flush_patched")
            AsyncioIntegration.setup_once()
            assert hasattr(loop, "_sentry_flush_patched")
            assert loop._sentry_flush_patched is True

    finally:
        if not loop.is_closed():
            loop.close()


@minimum_python_38
def test_loop_close_flushes_async_transport(sentry_init):
    from sentry_sdk.transport import ASYNC_TRANSPORT_AVAILABLE, AsyncHttpTransport

    if not ASYNC_TRANSPORT_AVAILABLE:
        pytest.skip("httpcore[asyncio] not installed")

    sentry_init(
        integrations=[AsyncioIntegration()],
    )

    # Save the current event loop to restore it later
    try:
        original_loop = asyncio.get_event_loop()
    except RuntimeError:
        original_loop = None

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        with patch("asyncio.get_running_loop", return_value=loop):
            AsyncioIntegration.setup_once()

        mock_client = Mock()
        mock_transport = Mock(spec=AsyncHttpTransport)
        mock_client.transport = mock_transport
        mock_client.close_async = AsyncMock(return_value=None)

        with patch("sentry_sdk.get_client", return_value=mock_client):
            loop.close()

        mock_client.close_async.assert_called_once()
        mock_client.close_async.assert_awaited_once()

    finally:
        if not loop.is_closed():
            loop.close()
        if original_loop:
            asyncio.set_event_loop(original_loop)


def run_with_eager_task_factory(sentry_init, main, task_factory=None):
    """
    Runs main() in a new event loop that had an eager task factory when the
    AsyncioIntegration was set up.
    """

    async def runner():
        loop = asyncio.get_running_loop()
        loop.set_task_factory(task_factory or asyncio.eager_task_factory)
        sentry_init(traces_sample_rate=1.0, integrations=[AsyncioIntegration()])
        # setup_once() runs once per process, so patch this loop explicitly
        patch_asyncio()
        return await main()

    return asyncio.run(runner())


@minimum_python_312
def test_eager_task_factory_stays_eager(sentry_init, capture_items):
    steps = []

    async def child():
        steps.append("child started")
        await asyncio.sleep(0)

    async def main():
        items = capture_items("span")
        with sentry_sdk.start_span(name="test_span"):
            task = asyncio.create_task(child())
            steps.append("create_task returned")
            await task
        sentry_sdk.flush()
        return items

    items = run_with_eager_task_factory(sentry_init, main)

    assert steps == ["child started", "create_task returned"]

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["name"] == "test_span"

    (span,) = [item.payload for item in items]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert span["name"] == child.__qualname__
    assert span["parent_span_id"] == segment["span_id"]


@minimum_python_312
def test_eager_task_factory_is_recognizable(sentry_init):
    async def main():
        return asyncio.get_running_loop().get_task_factory()

    task_factory = run_with_eager_task_factory(sentry_init, main)

    assert task_factory.__code__ is asyncio.eager_task_factory.__code__


@minimum_python_312
def test_eager_task_factory_keeps_custom_task_constructor(sentry_init):
    class CustomTask(asyncio.Task):
        pass

    async def main():
        task = asyncio.create_task(foo())
        await task
        return task

    task = run_with_eager_task_factory(
        sentry_init, main, asyncio.create_eager_task_factory(CustomTask)
    )

    assert isinstance(task, CustomTask)


@minimum_python_312
def test_eager_task_factory_patched_once(sentry_init):
    async def main():
        loop = asyncio.get_running_loop()
        task_factory = loop.get_task_factory()
        patch_asyncio()
        return task_factory, loop.get_task_factory()

    first, second = run_with_eager_task_factory(sentry_init, main)

    assert first is second


@minimum_python_312
def test_eager_task_factory_with_anyio_task_group(sentry_init, capture_items):
    anyio = pytest.importorskip("anyio")
    steps = []

    async def child(event):
        steps.append(asyncio.current_task().get_name())
        await event.wait()

    async def main():
        items = capture_items("span")
        with sentry_sdk.start_span(name="test_span"):
            async with anyio.create_task_group() as tg:
                tg.start_soon(child, anyio.Event(), name="child task")
                steps.append("start_soon returned")
                await anyio.sleep(0.01)
                tg.cancel_scope.cancel()
        sentry_sdk.flush()
        return items

    items = run_with_eager_task_factory(sentry_init, main)

    # anyio defers task group children itself, which it can only do if it
    # recognizes the loop's task factory as eager
    assert steps == ["start_soon returned", "child task"]

    segment = items.pop().payload
    assert segment["is_segment"] is True
    assert segment["name"] == "test_span"

    (span,) = [item.payload for item in items]
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.FUNCTION
    assert span["parent_span_id"] == segment["span_id"]


@minimum_python_312
def test_eager_task_factory_with_unexpected_closure(sentry_init, monkeypatch):
    def task_factory(loop, coro, **kwargs):
        return asyncio.Task(coro, loop=loop, **kwargs)

    # Looks like an eager task factory, but holds no task constructor
    monkeypatch.setattr(asyncio, "eager_task_factory", task_factory)

    async def main():
        task = asyncio.create_task(foo())
        await task
        return asyncio.get_running_loop().get_task_factory()

    sentry_task_factory = run_with_eager_task_factory(sentry_init, main, task_factory)

    assert sentry_task_factory._is_sentry_task_factory
    assert sentry_task_factory is not task_factory


@minimum_python_38
@pytest.mark.parametrize("eager", [False, pytest.param(True, marks=minimum_python_312)])
def test_task_name(sentry_init, eager):
    async def main():
        if eager:
            asyncio.get_running_loop().set_task_factory(asyncio.eager_task_factory)
        sentry_init(integrations=[AsyncioIntegration()])
        # setup_once() runs once per process, so patch this loop explicitly
        patch_asyncio()

        named_task = asyncio.create_task(foo(), name="named task")
        unnamed_task = asyncio.create_task(foo())
        await asyncio.gather(named_task, unnamed_task)
        return named_task.get_name(), unnamed_task.get_name()

    named_task_name, unnamed_task_name = asyncio.run(main())

    assert named_task_name == "named task"
    # Python 3.13's create_task() renames tasks created by any task factory to
    # "None" if no name is passed
    if sys.version_info[:2] != (3, 13):
        assert unnamed_task_name == "foo (Sentry-wrapped)"
