import functools
import sys
from contextlib import nullcontext

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable, Integration
from sentry_sdk.scope import Scope, ScopeType, _current_scope, use_scope
from sentry_sdk.transport import AsyncHttpTransport
from sentry_sdk.utils import (
    event_from_exception,
    is_internal_task,
    logger,
    reraise,
)

try:
    import asyncio
    from asyncio.tasks import Task
except ImportError:
    raise DidNotEnable("asyncio not available")

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Coroutine
    from typing import Any, Callable, Optional, TypeVar

    from sentry_sdk._types import ExcInfo

    T = TypeVar("T", bound=Callable[..., Any])


def get_name(coro: "Any") -> str:
    return (
        getattr(coro, "__qualname__", None)
        or getattr(coro, "__name__", None)
        or "coroutine without __name__"
    )


def _wrap_coroutine(wrapped: "Coroutine[Any, Any, Any]") -> "Callable[[T], T]":
    # Only __name__ and __qualname__ are copied from function to coroutine in CPython
    return functools.partial(
        functools.update_wrapper,
        wrapped=wrapped,  # type: ignore
        assigned=("__name__", "__qualname__"),
        updated=(),
    )


def patch_loop_close() -> None:
    """Patch loop.close to flush pending events before shutdown."""
    # Atexit shutdown hook happens after the event loop is closed.
    # Therefore, it is necessary to patch the loop.close method to ensure
    # that pending events are flushed before the interpreter shuts down.
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No running loop → cannot patch now
        return

    if getattr(loop, "_sentry_flush_patched", False):
        return

    async def _flush() -> None:
        client = sentry_sdk.get_client()
        if not client.is_active():
            return

        try:
            if not isinstance(client.transport, AsyncHttpTransport):
                return

            await client.close_async()
        except Exception:
            logger.warning("Sentry flush failed during loop shutdown", exc_info=True)

    orig_close = loop.close

    def _patched_close() -> None:
        try:
            loop.run_until_complete(_flush())
        except Exception:
            logger.debug(
                "Could not flush Sentry events during loop close", exc_info=True
            )
        finally:
            orig_close()

    loop.close = _patched_close  # type: ignore
    loop._sentry_flush_patched = True  # type: ignore


def _get_eager_task_constructor(task_factory: "Any") -> "Optional[Callable[..., Any]]":
    """
    Returns the task constructor of an eager task factory (Python 3.12+), and
    None for any other task factory.
    """
    # There is no public way to tell whether a task factory is eager, so
    # libraries that need to know (anyio, for one) compare code objects: every
    # factory returned by asyncio.create_eager_task_factory(),
    # asyncio.eager_task_factory included, shares the same one.
    eager_task_factory = getattr(asyncio, "eager_task_factory", None)
    if (
        eager_task_factory is None
        or getattr(task_factory, "__code__", None) is not eager_task_factory.__code__
    ):
        return None

    # WARNING:
    # This relies on create_eager_task_factory() closing over
    # custom_task_constructor only. If asyncio changes that, the factory is
    # treated like any other task factory.
    try:
        (cell,) = task_factory.__closure__
    except (TypeError, ValueError):
        return None

    task_constructor = cell.cell_contents
    return task_constructor if callable(task_constructor) else None


def _create_task_with_factory(
    orig_task_factory: "Any",
    loop: "asyncio.AbstractEventLoop",
    coro: "Coroutine[Any, Any, Any]",
    **kwargs: "Any",
) -> "asyncio.Task[Any]":
    task = None

    # Trying to use user set task factory (if there is one)
    if orig_task_factory:
        task = orig_task_factory(loop, coro, **kwargs)

    if task is None:
        # The default task factory in `asyncio` does not have its own function
        # but is just a couple of lines in `asyncio.base_events.create_task()`
        # Those lines are copied here.

        # WARNING:
        # If the default behavior of the task creation in asyncio changes,
        # this will break!
        task = Task(coro, loop=loop, **kwargs)
        if task._source_traceback:  # type: ignore
            del task._source_traceback[-1]  # type: ignore

    return task


def patch_asyncio() -> None:
    orig_task_factory = None
    try:
        loop = asyncio.get_running_loop()
        orig_task_factory = loop.get_task_factory()

        # Check if already patched
        if getattr(orig_task_factory, "_is_sentry_task_factory", False):
            return

        inner_task_factory: "Any" = orig_task_factory
        eager_task_constructor = _get_eager_task_constructor(orig_task_factory)

        if eager_task_constructor is not None:
            # Create tasks with the original constructor, not the original
            # factory. The factory makes every task eager unless it is told
            # otherwise, which it can only be from Python 3.14, and a library
            # that calls the constructor below directly does so to get a task
            # that is not eager.
            def _task_factory_from_constructor(
                loop: "asyncio.AbstractEventLoop",
                coro: "Coroutine[Any, Any, Any]",
                **kwargs: "Any",
            ) -> "Any":
                return eager_task_constructor(coro, loop=loop, **kwargs)

            inner_task_factory = _task_factory_from_constructor

        def _sentry_task_factory(
            loop: "asyncio.AbstractEventLoop",
            coro: "Coroutine[Any, Any, Any]",
            **kwargs: "Any",
        ) -> "asyncio.Future[Any]":
            # Check if this is an internal Sentry task
            if is_internal_task():
                return _create_task_with_factory(
                    inner_task_factory, loop, coro, **kwargs
                )

            # Use the scope from when the task is created, not when it first runs.
            context = kwargs.get("context")
            if context is None:
                current_scope = sentry_sdk.get_current_scope()
            else:
                # Context.run() fails if the context is already entered.
                current_scope = context.get(_current_scope)
                if current_scope is None:
                    current_scope = Scope(ty=ScopeType.CURRENT)

            forked_current_scope = current_scope.fork()

            @_wrap_coroutine(coro)
            async def _task_with_sentry_span_creation() -> "Any":
                result = None
                client = sentry_sdk.get_client()
                integration = client.get_integration(AsyncioIntegration)
                task_spans = integration.task_spans if integration else False

                with sentry_sdk.isolation_scope(), use_scope(forked_current_scope):
                    span_ctx = nullcontext()
                    if task_spans and sentry_sdk.get_current_span() is not None:
                        span_ctx = sentry_sdk.start_span(
                            name=get_name(coro),
                            attributes={
                                ATTRIBUTE.SENTRY_OP: OP.FUNCTION,
                                ATTRIBUTE.SENTRY_ORIGIN: AsyncioIntegration.origin,
                            },
                        )

                    with span_ctx:
                        try:
                            result = await coro
                        except StopAsyncIteration:
                            raise
                        except Exception:
                            reraise(*_capture_exception())

                return result

            task = _create_task_with_factory(
                inner_task_factory, loop, _task_with_sentry_span_creation(), **kwargs
            )

            # Unless the caller named the task, name it after the original
            # coroutine. From Python 3.14, create_task() passes the name to the
            # task factory and doesn't set it on the task afterwards.
            if kwargs.get("name") is None:
                try:
                    task.set_name(f"{get_name(coro)} (Sentry-wrapped)")
                except AttributeError:
                    # set_name might not be available in all Python versions
                    pass

            return task

        task_factory: "Any" = _sentry_task_factory

        if eager_task_constructor is not None:
            # Wrapping an eager task factory in a plain function hides that it
            # is eager. Install a factory that is itself recognizable as eager
            # and do the wrapping in its task constructor instead.
            def _sentry_task_constructor(
                coro: "Coroutine[Any, Any, Any]",
                *,
                loop: "asyncio.AbstractEventLoop",
                **kwargs: "Any",
            ) -> "asyncio.Future[Any]":
                return _sentry_task_factory(loop, coro, **kwargs)

            task_factory = asyncio.create_eager_task_factory(  # type: ignore[attr-defined]
                _sentry_task_constructor
            )

        task_factory._is_sentry_task_factory = True
        loop.set_task_factory(task_factory)

    except RuntimeError:
        # When there is no running loop, we have nothing to patch.
        logger.warning(
            "There is no running asyncio loop so there is nothing Sentry can patch. "
            "Please make sure you call sentry_sdk.init() within a running "
            "asyncio loop for the AsyncioIntegration to work. "
            "See https://docs.sentry.io/platforms/python/integrations/asyncio/"
        )


def _capture_exception() -> "ExcInfo":
    exc_info = sys.exc_info()

    client = sentry_sdk.get_client()

    integration = client.get_integration(AsyncioIntegration)
    if integration is not None:
        event, hint = event_from_exception(
            exc_info,
            mechanism={"type": "asyncio", "handled": False},
        )
        sentry_sdk.capture_event(event, hint=hint)

    return exc_info


class AsyncioIntegration(Integration):
    identifier = "asyncio"
    origin = f"auto.function.{identifier}"

    def __init__(self, task_spans: bool = True) -> None:
        self.task_spans = task_spans

    @staticmethod
    def setup_once() -> None:
        patch_asyncio()
        patch_loop_close()


def enable_asyncio_integration(*args: "Any", **kwargs: "Any") -> None:
    """
    Enable AsyncioIntegration with the provided options.

    This is useful in scenarios where Sentry needs to be initialized before
    an event loop is set up, but you still want to instrument asyncio once there
    is an event loop. In that case, you can sentry_sdk.init() early on without
    the AsyncioIntegration and then, once the event loop has been set up,
    execute:

    ```python
    from sentry_sdk.integrations.asyncio import enable_asyncio_integration

    async def async_entrypoint():
        enable_asyncio_integration()
    ```

    Any arguments provided will be passed to AsyncioIntegration() as is.

    If AsyncioIntegration has already patched the current event loop, this
    function won't have any effect.

    If AsyncioIntegration was provided in
    sentry_sdk.init(disabled_integrations=[...]), this function will ignore that
    and the integration will be enabled.
    """
    client = sentry_sdk.get_client()
    if not client.is_active():
        return

    # This function purposefully bypasses the integration machinery in
    # integrations/__init__.py. _installed_integrations/_processed_integrations
    # is used to prevent double patching the same module, but in the case of
    # the AsyncioIntegration, we don't monkeypatch the standard library directly,
    # we patch the currently running event loop, and we keep the record of doing
    # that on the loop itself.
    logger.debug("Setting up integration asyncio")

    integration = AsyncioIntegration(*args, **kwargs)
    integration.setup_once()

    if "asyncio" not in client.integrations:
        client.integrations["asyncio"] = integration
