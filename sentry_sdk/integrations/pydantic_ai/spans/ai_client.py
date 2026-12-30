import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span, _AgentFrameworkChatGenerationContext
from sentry_sdk.utils import capture_internal_exceptions

from ..consts import OTEL_INSTRUMENTATION_SETTINGS, SPAN_ORIGIN
from ..utils import (
    _get_model_name,
    _set_agent_data,
    _set_tool_definitions,
)
from .utils import (
    _set_usage_data,
)

if TYPE_CHECKING:
    from typing import Any, Optional

    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model, ModelRequestParameters
    from pydantic_ai.settings import ModelSettings

try:
    from pydantic_ai import ModelRequest, ModelResponse
    from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")

try:
    from pydantic_ai.messages import RetryFeedbackPart
except ImportError:
    RetryFeedbackPart = None  # type: ignore[misc,assignment]


def _get_system_instructions(
    messages: "list[ModelMessage]",
) -> "Optional[str]":
    """
    Mirrors pydantic-ai's lookup of the instructions in the message history:
    https://github.com/pydantic/pydantic-ai/blob/3431bf6e615cc7571bb97a272081df311612839b/pydantic_ai_slim/pydantic_ai/_instrumentation.py#L1936-L1990
    """
    last_two_requests: "list[ModelRequest]" = []
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            last_two_requests.append(message)
            if len(last_two_requests) == 2:
                break
            if message.instructions is not None:
                return message.instructions

    if len(last_two_requests) == 2:
        most_recent_request, second_most_recent_request = last_two_requests

        # Tool result requests may not carry instructions, so use the previous request's.
        if all(
            isinstance(part, (ToolReturnPart, RetryPromptPart))
            or (RetryFeedbackPart is not None and isinstance(part, RetryFeedbackPart))
            for part in most_recent_request.parts
        ):
            return second_most_recent_request.instructions

    return None


def _set_input_messages(span: "Span", messages: "list[ModelMessage]") -> None:
    """Set input messages data on a span."""
    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        return

    if not messages:
        return

    instructions = _get_system_instructions(messages)
    if instructions is not None:
        span.set_attribute(
            ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS,
            json.dumps([{"type": "text", "content": instructions}]),
        )

    otel_messages = None
    with capture_internal_exceptions():
        otel_messages = OTEL_INSTRUMENTATION_SETTINGS.messages_to_otel_messages(
            messages
        )

    if otel_messages is None:
        return

    for message in otel_messages:
        for part in message["parts"]:
            if part["type"] != "thinking":
                continue
            part["type"] = "reasoning"  # type: ignore[typeddict-item]

    span.set_attribute(ATTRIBUTE.GEN_AI_INPUT_MESSAGES, json.dumps(otel_messages))


def _set_output_data(
    span: "Span",
    response: "Optional[ModelResponse]",
) -> None:
    """Set output data on a span."""
    if not response:
        return

    span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_MODEL, response.model_name)  # type: ignore[arg-type]

    if response.finish_reason is not None:
        finish_reasons: "list[str]" = [response.finish_reason]
        span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_FINISH_REASONS, finish_reasons)

    if response.provider_response_id is not None:
        span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_ID, response.provider_response_id)

    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]:
        return

    otel_messages = None
    with capture_internal_exceptions():
        otel_messages = OTEL_INSTRUMENTATION_SETTINGS.messages_to_otel_messages(
            [response]
        )

    if otel_messages is None:
        return

    for message in otel_messages:
        for part in message["parts"]:
            if part["type"] != "thinking":
                continue
            part["type"] = "reasoning"  # type: ignore[typeddict-item]

    span.set_attribute(ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES, json.dumps(otel_messages))


def ai_client_context(
    messages: "list[ModelMessage]",
    agent: "Optional[Agent[Any, Any]]",
    model: "Model",
    model_settings: "Optional[ModelSettings]",
    model_request_parameters: "ModelRequestParameters",
    version: "Optional[tuple[int, ...]]",
) -> "_AgentFrameworkChatGenerationContext":
    """Create a span for an AI client call (model request).

    Args:
        messages: Full conversation history (list of messages)
        agent: Agent object
        model: Model object
        model_settings: Model settings
        model_request_parameters: Model request parameters
    """
    model_name = _get_model_name(model) or "unknown"

    context = _AgentFrameworkChatGenerationContext(
        name=f"chat {model_name}",
        attributes={
            ATTRIBUTE.SENTRY_OP: OP.GEN_AI_CHAT,
            ATTRIBUTE.SENTRY_ORIGIN: SPAN_ORIGIN,
            ATTRIBUTE.GEN_AI_OPERATION_NAME: "chat",
        },
    )

    _set_agent_data(context.span, agent)

    # Extract model information
    model_obj = model
    if not model_obj and agent and hasattr(agent, "model"):
        model_obj = agent.model

    if model_obj:
        # Set system from model
        if hasattr(model_obj, "system"):
            context.span.set_attribute(ATTRIBUTE.GEN_AI_PROVIDER_NAME, model_obj.system)

        # Set model name
        model_name = _get_model_name(model_obj)
        if model_name:
            context.span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_MODEL, model_name)

    # Extract model settings
    settings = model_settings
    if not settings and agent and hasattr(agent, "model_settings"):
        settings = agent.model_settings

    if isinstance(settings, dict):
        max_tokens = settings.get("max_tokens")
        if max_tokens is not None:
            context.span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS, max_tokens)

        temperature = settings.get("temperature")
        if temperature is not None:
            context.span.set_attribute(
                ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE, temperature
            )

        top_p = settings.get("top_p")
        if top_p is not None:
            context.span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_TOP_P, top_p)

        top_k = settings.get("top_k")
        if top_k is not None:
            context.span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_TOP_K, top_k)

        frequency_penalty = settings.get("frequency_penalty")
        if frequency_penalty is not None:
            context.span.set_attribute(
                ATTRIBUTE.GEN_AI_REQUEST_FREQUENCY_PENALTY, frequency_penalty
            )

        presence_penalty = settings.get("presence_penalty")
        if presence_penalty is not None:
            context.span.set_attribute(
                ATTRIBUTE.GEN_AI_REQUEST_PRESENCE_PENALTY, presence_penalty
            )

        seed = settings.get("seed")
        if seed is not None:
            context.span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_SEED, seed)

        thinking = settings.get("thinking")
        if isinstance(thinking, str):
            context.span.set_attribute(
                ATTRIBUTE.GEN_AI_REQUEST_REASONING_LEVEL, thinking
            )

    _set_tool_definitions(context.span, model_request_parameters, version)

    # Set input messages (full conversation history)
    if messages:
        _set_input_messages(context.span, messages)

    return context


def update_ai_client_span(
    span: "Span",
    model_response: "Optional[ModelResponse]",
    version: "Optional[tuple[int, ...]]",
) -> None:
    """Update the AI client span with response data."""
    if not span:
        return

    # Set usage data if available
    if model_response and hasattr(model_response, "usage"):
        _set_usage_data(span, model_response.usage, version)

    # Set output data
    _set_output_data(span, model_response)
