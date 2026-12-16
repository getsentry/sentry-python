import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span, _AgentFrameworkChatGenerationContext

from ..consts import OTEL_INSTRUMENTATION_SETTINGS, SPAN_ORIGIN
from ..utils import (
    _get_model_name,
    _set_agent_data,
    _set_available_tools,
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
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")


def _get_system_instructions(
    messages: "list[ModelMessage]",
) -> "Optional[str]":
    """
    Mirrors pydantic-ai's lookup of the instructions in the current request:
    https://github.com/pydantic/pydantic-ai/blob/5750cd69b8eab08a4b818dbf7e908ae4d069ef34/pydantic_ai_slim/pydantic_ai/_instrumentation.py#L1509-L1520
    """
    requests_seen = 0
    for msg in reversed(messages):
        if isinstance(msg, ModelRequest):
            if msg.instructions is not None:
                return msg.instructions
            requests_seen += 1
            if requests_seen == 2:
                break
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

    span.set_attribute(
        ATTRIBUTE.GEN_AI_INPUT_MESSAGES,
        json.dumps(OTEL_INSTRUMENTATION_SETTINGS.messages_to_otel_messages(messages)),
    )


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

    span.set_attribute(
        ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES,
        json.dumps(
            [
                {
                    "role": "assistant",
                    "parts": response.otel_message_parts(OTEL_INSTRUMENTATION_SETTINGS),
                }
            ]
        ),
    )


def ai_client_context(
    messages: "list[ModelMessage]",
    agent: "Optional[Agent[Any, Any]]",
    model: "Model",
    model_settings: "Optional[ModelSettings]",
    model_request_parameters: "ModelRequestParameters",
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

    _set_available_tools(context.span, model_request_parameters)

    # Set input messages (full conversation history)
    if messages:
        _set_input_messages(context.span, messages)

    return context


def update_ai_client_span(
    span: "Span",
    model_response: "Optional[ModelResponse]",
) -> None:
    """Update the AI client span with response data."""
    if not span:
        return

    # Set usage data if available
    if model_response and hasattr(model_response, "usage"):
        _set_usage_data(span, model_response.usage)

    # Set output data
    _set_output_data(span, model_response)
