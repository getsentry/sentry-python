import sys
from functools import wraps
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span
from sentry_sdk.utils import capture_internal_exceptions, reraise

from ..spans import (
    invoke_agent_span,
    update_invoke_agent_span,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Coroutine, Optional, TypeVar

    T = TypeVar("T")


try:
    import agents
except ImportError:
    raise DidNotEnable("OpenAI Agents not installed")


def _has_active_agent_span(context_wrapper: "agents.RunContextWrapper") -> bool:
    """Check if there's an active agent span for this context"""
    return getattr(context_wrapper, "_sentry_current_agent", None) is not None


def _get_current_agent(
    context_wrapper: "agents.RunContextWrapper",
) -> "Optional[agents.Agent]":
    """Get the current agent from context wrapper"""
    return getattr(context_wrapper, "_sentry_current_agent", None)


def _maybe_start_agent_span(
    context_wrapper: "Optional[agents.RunContextWrapper]",
    agent: "Optional[agents.Agent]",
    should_run_agent_start_hooks: bool,
    span_kwargs: "dict[str, Any]",
    is_streaming: bool = False,
) -> "Optional[Span]":
    """
    Start an agent invocation span if conditions are met.
    Handles ending any existing span for a different agent.

    Returns the new span if started, or the existing span if conditions aren't met.
    """
    if not (should_run_agent_start_hooks and agent and context_wrapper):
        return getattr(context_wrapper, "_sentry_agent_span", None)

    # End any existing span for a different agent
    if _has_active_agent_span(context_wrapper):
        current_agent = _get_current_agent(context_wrapper)
        if current_agent and current_agent != agent:
            span = getattr(context_wrapper, "_sentry_agent_span", None)
            if span:
                update_invoke_agent_span(span=span, agent=agent)
                span.__exit__(None, None, None)
                delattr(context_wrapper, "_sentry_agent_span")

    # Store the agent on the context wrapper so we can access it later
    context_wrapper._sentry_current_agent = agent  # type: ignore[attr-defined]
    span = invoke_agent_span(context_wrapper, agent, span_kwargs)
    context_wrapper._sentry_agent_span = span  # type: ignore[attr-defined]
    agent._sentry_agent_span = span

    if not is_streaming:
        return span

    span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_STREAMING, True)

    return span


def _create_run_single_turn_wrapper(
    original_run_single_turn: "Callable[..., Coroutine[Any, Any, T]]",
) -> "Callable[..., Coroutine[Any, Any, T]]":
    """
    Patched _run_single_turn that
    - creates agent invocation spans if there is no already active agent invocation span.
    - ends the agent invocation span if and only if an exception is raised in `_run_single_turn()`.
    """

    @wraps(original_run_single_turn)
    async def patched_run_single_turn(*args: "Any", **kwargs: "Any") -> "T":
        # openai-agents >= 0.14 passes `bindings: AgentBindings` instead of `agent`.
        bindings = kwargs.get("bindings")
        agent: "Optional[agents.Agent]" = (
            getattr(bindings, "public_agent", None)
            if bindings is not None
            else kwargs.get("agent")
        )
        context_wrapper: "Optional[agents.RunContextWrapper]" = kwargs.get(
            "context_wrapper"
        )
        should_run_agent_start_hooks = kwargs.get("should_run_agent_start_hooks", False)

        span = _maybe_start_agent_span(
            context_wrapper, agent, should_run_agent_start_hooks, kwargs
        )

        if span is None or span.end_timestamp is not None:
            return await original_run_single_turn(*args, **kwargs)

        try:
            result = await original_run_single_turn(*args, **kwargs)
        except Exception:
            exc_info = sys.exc_info()
            with capture_internal_exceptions():
                span = getattr(context_wrapper, "_sentry_agent_span", None)
                if span:
                    update_invoke_agent_span(span=span, agent=agent)
                    span.__exit__(*exc_info)
                    delattr(context_wrapper, "_sentry_agent_span")
            reraise(*exc_info)

        return result

    return patched_run_single_turn


def _create_run_single_turn_streamed_wrapper(
    original_run_single_turn_streamed: "Callable[..., Coroutine[Any, Any, T]]",
) -> "Callable[..., Coroutine[Any, Any, T]]":
    """
    Patched _run_single_turn_streamed that
    - creates agent invocation spans for streaming if there is no already active agent invocation span.
    - ends the agent invocation span if and only if `_run_single_turn_streamed()` raises an exception.

    Note: Unlike _run_single_turn which uses keyword-only arguments (*,),
    _run_single_turn_streamed uses positional arguments. The call signature <v0.14 is:
    _run_single_turn_streamed(
        streamed_result,              # args[0]
        agent,                        # args[1]
        hooks,                        # args[2]
        context_wrapper,              # args[3]
        run_config,                   # args[4]
        should_run_agent_start_hooks, # args[5]
        tool_use_tracker,             # args[6]
        all_tools,                    # args[7]
        server_conversation_tracker,  # args[8] (optional)
    )

    The call signature >=v0.14 is:
    _run_single_turn_streamed(
        streamed_result,              # args[0]
        bindings,                     # args[1]
        hooks,                        # args[2]
        context_wrapper,              # args[3]
        run_config,                   # args[4]
        should_run_agent_start_hooks, # args[5]
        tool_use_tracker,             # args[6]
        all_tools,                    # args[7]
        server_conversation_tracker,  # args[8] (optional)
    )
    """

    @wraps(original_run_single_turn_streamed)
    async def patched_run_single_turn_streamed(*args: "Any", **kwargs: "Any") -> "T":
        streamed_result = args[0] if len(args) > 0 else kwargs.get("streamed_result")
        # openai-agents >= 0.14 passes `bindings: AgentBindings` at args[1] instead of `agent`.
        agent_or_bindings = (
            args[1] if len(args) > 1 else kwargs.get("bindings", kwargs.get("agent"))
        )
        agent = getattr(agent_or_bindings, "public_agent", agent_or_bindings)
        context_wrapper = args[3] if len(args) > 3 else kwargs.get("context_wrapper")
        should_run_agent_start_hooks = bool(
            args[5]
            if len(args) > 5
            else kwargs.get("should_run_agent_start_hooks", False)
        )

        span_kwargs: "dict[str, Any]" = {}
        if streamed_result and hasattr(streamed_result, "input"):
            span_kwargs["original_input"] = streamed_result.input

        span = _maybe_start_agent_span(
            context_wrapper,
            agent,
            should_run_agent_start_hooks,
            span_kwargs,
            is_streaming=True,
        )

        if span is None or span.end_timestamp is not None:
            return await original_run_single_turn_streamed(*args, **kwargs)

        try:
            result = await original_run_single_turn_streamed(*args, **kwargs)
        except Exception:
            exc_info = sys.exc_info()
            with capture_internal_exceptions():
                span = getattr(context_wrapper, "_sentry_agent_span", None)
                if span:
                    update_invoke_agent_span(span=span, agent=agent)
                    span.__exit__(*exc_info)
                    delattr(context_wrapper, "_sentry_agent_span")
            reraise(*exc_info)

        return result

    return patched_run_single_turn_streamed


def _create_execute_handoffs_wrapper(
    original_execute_handoffs: "Callable[..., Coroutine[Any, Any, T]]",
) -> "Callable[..., Coroutine[Any, Any, T]]":
    """
    Patched execute_handoffs that
    - creates and manages handoff spans.
    - ends the agent invocation span.
    """

    @wraps(original_execute_handoffs)
    async def patched_execute_handoffs(*args: "Any", **kwargs: "Any") -> "T":
        context_wrapper: "Optional[agents.RunContextWrapper]" = kwargs.get(
            "context_wrapper"
        )
        # openai-agents >= 0.14 renamed `agent` to `public_agent`.
        agent: "Optional[agents.Agent]" = kwargs.get(
            "public_agent", kwargs.get("agent")
        )

        # Call original method with all parameters
        try:
            result = await original_execute_handoffs(*args, **kwargs)
        except Exception:
            exc_info = sys.exc_info()
            with capture_internal_exceptions():
                span = getattr(context_wrapper, "_sentry_agent_span", None)
                if span:
                    update_invoke_agent_span(span=span, agent=agent)
                    span.__exit__(*exc_info)
                    delattr(context_wrapper, "_sentry_agent_span")
            reraise(*exc_info)

        span = getattr(context_wrapper, "_sentry_agent_span", None)
        if span:
            update_invoke_agent_span(span=span, agent=agent)
            span.__exit__(None, None, None)
            delattr(context_wrapper, "_sentry_agent_span")

        return result

    return patched_execute_handoffs


def _create_execute_final_output_wrapper(
    original_execute_final_output: "Callable[..., Coroutine[Any, Any, T]]",
) -> "Callable[..., Coroutine[Any, Any, T]]":
    """
    Patched execute_final_output that ends the agent invocation span.
    """

    @wraps(original_execute_final_output)
    async def patched_execute_final_output(*args: "Any", **kwargs: "Any") -> "T":
        # openai-agents >= 0.14 renamed `agent` to `public_agent`.
        agent = kwargs.get("public_agent", kwargs.get("agent"))
        context_wrapper = kwargs.get("context_wrapper")
        final_output = kwargs.get("final_output")

        if (
            not agent
            or not context_wrapper
            or not _has_active_agent_span(context_wrapper)
        ):
            return await original_execute_final_output(*args, **kwargs)

        try:
            result = await original_execute_final_output(*args, **kwargs)
        except Exception:
            exc_info = sys.exc_info()
            with capture_internal_exceptions():
                span = getattr(context_wrapper, "_sentry_agent_span", None)
                if span:
                    update_invoke_agent_span(
                        span=span, agent=agent, output=final_output
                    )
                    span.__exit__(*exc_info)
                    delattr(context_wrapper, "_sentry_agent_span")
            reraise(*exc_info)

        span = getattr(context_wrapper, "_sentry_agent_span", None)
        if span:
            update_invoke_agent_span(span=span, agent=agent, output=final_output)
            span.__exit__(None, None, None)
            delattr(context_wrapper, "_sentry_agent_span")

        return result

    return patched_execute_final_output
