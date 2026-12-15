import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.ai.utils import (
    normalize_message_roles,
    set_data_normalized,
)
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span, _AgentFrameworkChatGenerationContext
from sentry_sdk.utils import safe_serialize

from ..consts import SPAN_ORIGIN
from ..utils import (
    _get_model_name,
    _set_agent_data,
    _set_available_tools,
)
from .utils import (
    _set_usage_data,
)

if TYPE_CHECKING:
    from typing import Any, Dict, List, Optional, Union

    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage, SystemPromptPart
    from pydantic_ai.models import Model
    from pydantic_ai.settings import ModelSettings

    from sentry_sdk import _types

try:
    from pydantic_ai import ModelRequest, ModelResponse
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")

try:
    from pydantic_ai.messages import (
        BaseToolCallPart,
        BaseToolReturnPart,
        BinaryContent,
        ImageUrl,
        SystemPromptPart,
        TextPart,
        ThinkingPart,
        UserPromptPart,
    )
except ImportError:
    # Fallback if these classes are not available
    BaseToolCallPart = None  # type: ignore[misc,assignment]
    BaseToolReturnPart = None  # type: ignore[misc,assignment]
    SystemPromptPart = None  # type: ignore[misc,assignment]
    UserPromptPart = None  # type: ignore[misc,assignment]
    TextPart = None  # type: ignore[misc,assignment]
    ThinkingPart = None  # type: ignore[misc,assignment]
    BinaryContent = None  # type: ignore[misc,assignment]
    ImageUrl = None  # type: ignore[misc,assignment]
    ThinkingPart = None  # type: ignore[misc,assignment]


def _transform_system_instructions(
    permanent_instructions: "list[SystemPromptPart]",
    current_instructions: "list[str]",
) -> "list[_types.TextPart]":
    text_parts: "list[_types.TextPart]" = [
        {
            "type": "text",
            "content": instruction.content,
        }
        for instruction in permanent_instructions
    ]

    text_parts.extend(
        {
            "type": "text",
            "content": instruction,
        }
        for instruction in current_instructions
    )

    return text_parts


def _get_system_instructions(
    messages: "list[ModelMessage]",
) -> "tuple[list[SystemPromptPart], list[str]]":
    permanent_instructions = []
    current_instructions = []

    for msg in messages:
        if hasattr(msg, "parts"):
            for part in msg.parts:
                if SystemPromptPart is not None and isinstance(part, SystemPromptPart):
                    permanent_instructions.append(part)

        if hasattr(msg, "instructions") and msg.instructions is not None:
            current_instructions.append(msg.instructions)

    return permanent_instructions, current_instructions


def _set_input_messages(span: "Span", messages: "list[ModelMessage]") -> None:
    """Set input messages data on a span."""
    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        return

    if not messages:
        return

    permanent_instructions, current_instructions = _get_system_instructions(messages)
    if len(permanent_instructions) > 0 or len(current_instructions) > 0:
        span.set_attribute(
            ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS,
            json.dumps(
                _transform_system_instructions(
                    permanent_instructions, current_instructions
                )
            ),
        )

    try:
        formatted_messages = []

        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    role = "user"
                    # Use isinstance checks with proper base classes
                    if SystemPromptPart is not None and isinstance(
                        part, SystemPromptPart
                    ):
                        continue
                    elif BaseToolReturnPart is not None and isinstance(
                        part, BaseToolReturnPart
                    ):
                        role = "tool"

                    content: "List[Dict[str, Any] | str]" = []
                    tool_call_id = None

                    # Handle ToolReturnPart (tool result)
                    if BaseToolReturnPart is not None and isinstance(
                        part, BaseToolReturnPart
                    ):
                        tool_call_id = part.tool_name
                        content.append({"type": "text", "text": str(part.content)})
                    # Handle regular content
                    elif hasattr(part, "content"):
                        if isinstance(part.content, str):
                            content.append({"type": "text", "text": part.content})
                        elif isinstance(part.content, list):
                            for item in part.content:
                                if isinstance(item, str):
                                    content.append({"type": "text", "text": item})
                                elif ImageUrl is not None and isinstance(
                                    item, ImageUrl
                                ):
                                    content.append(
                                        {
                                            "type": "uri",
                                            "modality": "image",
                                            "uri": item.url,
                                        }
                                    )
                                elif BinaryContent is not None and isinstance(
                                    item, BinaryContent
                                ):
                                    content.append(
                                        {
                                            "type": "blob",
                                            "mime_type": item.media_type,
                                        }
                                    )
                                else:
                                    content.append(safe_serialize(item))
                        else:
                            content.append({"type": "text", "text": str(part.content)})
                    if content:
                        message: "Dict[str, Any]" = {"role": role}
                        message["content"] = content
                        if tool_call_id:
                            message["tool_call_id"] = tool_call_id
                        formatted_messages.append(message)

            if not isinstance(msg, ModelResponse):
                continue

            for part in msg.parts:
                role = "user"

                if (
                    (TextPart is not None and isinstance(part, TextPart))
                    or (ThinkingPart is not None and isinstance(part, ThinkingPart))
                    or (
                        BaseToolCallPart is not None
                        and isinstance(part, BaseToolCallPart)
                    )
                ):
                    role = "assistant"
                elif BaseToolReturnPart is not None and isinstance(
                    part, BaseToolReturnPart
                ):
                    role = "tool"

                content: "List[Dict[str, Any] | str]" = []
                tool_calls = None
                tool_call_id = None

                # Handle ToolCallPart (assistant requesting tool use)
                if BaseToolCallPart is not None and isinstance(part, BaseToolCallPart):
                    tool_calls = [
                        {"name": part.tool_name, "arguments": safe_serialize(part.args)}
                    ]
                # Handle ToolReturnPart (tool result)
                elif BaseToolReturnPart is not None and isinstance(
                    part, BaseToolReturnPart
                ):
                    tool_call_id = part.tool_name
                    content.append({"type": "text", "text": str(part.content)})
                # Handle regular content
                elif hasattr(part, "content"):
                    if isinstance(part.content, str):
                        content.append({"type": "text", "text": part.content})
                    else:
                        content.append({"type": "text", "text": str(part.content)})
                # Add message if we have content or tool calls
                if content or tool_calls:
                    message: "Dict[str, Any]" = {"role": role}
                    if content:
                        message["content"] = content
                    if tool_calls:
                        message["tool_calls"] = tool_calls
                    if tool_call_id:
                        message["tool_call_id"] = tool_call_id
                    formatted_messages.append(message)

        if formatted_messages:
            normalized_messages = normalize_message_roles(formatted_messages)
            set_data_normalized(
                span,
                ATTRIBUTE.GEN_AI_REQUEST_MESSAGES,
                normalized_messages,
                unpack=False,
            )
    except Exception:
        # If we fail to format messages, just skip it
        pass


def _set_output_data(
    span: "Span",
    response: "Optional[ModelResponse]",
) -> None:
    """Set output data on a span."""
    if not response:
        return

    span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_MODEL, response.model_name)  # type: ignore[arg-type]

    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]:
        return

    try:
        if hasattr(response, "parts"):
            parts: "list[Union[_types.TextPart, _types.ReasoningPart, _types.ToolCallPart]]" = []

            for part in response.parts:
                if (
                    TextPart is not None
                    and isinstance(part, TextPart)
                    and hasattr(part, "content")
                ):
                    parts.append({"type": "text", "content": part.content})

                elif ThinkingPart is not None and isinstance(part, ThinkingPart):
                    parts.append(
                        {
                            "type": "reasoning",
                            "content": part.content,
                        }
                    )

                elif BaseToolCallPart is not None and isinstance(
                    part, BaseToolCallPart
                ):
                    tool_part: "_types.ToolCallPart" = {"type": "tool_call"}
                    if hasattr(part, "tool_name"):
                        tool_part["name"] = part.tool_name
                    if hasattr(part, "args"):
                        tool_part["arguments"] = safe_serialize(part.args)
                    parts.append(tool_part)

            if parts:
                span.set_attribute(
                    ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES,
                    json.dumps([{"role": "assistant", "parts": parts}]),
                )

    except Exception:
        # If we fail to format output, just skip it
        pass


def ai_client_context(
    messages: "list[ModelMessage]",
    agent: "Optional[Agent[Any, Any]]",
    model: "Model",
    model_settings: "Optional[ModelSettings]",
) -> "_AgentFrameworkChatGenerationContext":
    """Create a span for an AI client call (model request).

    Args:
        messages: Full conversation history (list of messages)
        agent: Agent object
        model: Model object
        model_settings: Model settings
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

    if settings:
        settings_map = {
            "max_tokens": ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS,
            "temperature": ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE,
            "top_p": ATTRIBUTE.GEN_AI_REQUEST_TOP_P,
            "frequency_penalty": ATTRIBUTE.GEN_AI_REQUEST_FREQUENCY_PENALTY,
            "presence_penalty": ATTRIBUTE.GEN_AI_REQUEST_PRESENCE_PENALTY,
        }

        # ModelSettings is a TypedDict (dict at runtime), so use dict access
        if isinstance(settings, dict):
            for setting_name, spandata_key in settings_map.items():
                value = settings.get(setting_name)
                if value is not None:
                    context.span.set_attribute(spandata_key, value)  # type: ignore[arg-type]
        else:
            # Fallback for object-style settings
            for setting_name, spandata_key in settings_map.items():
                if hasattr(settings, setting_name):
                    value = getattr(settings, setting_name)
                    if value is not None:
                        context.span.set_attribute(spandata_key, value)

    _set_available_tools(context.span, agent)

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
