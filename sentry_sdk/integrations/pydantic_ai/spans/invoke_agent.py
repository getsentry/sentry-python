import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span
from sentry_sdk.utils import capture_internal_exceptions

from ..consts import OTEL_INSTRUMENTATION_SETTINGS, SPAN_ORIGIN
from ..utils import (
    _set_agent_data,
)
from .ai_client import _get_system_instructions

if TYPE_CHECKING:
    from typing import Any, Optional, Sequence, Union

    from pydantic_ai import Agent, UserContent
    from pydantic_ai.realtime.settings import RealtimeModelSettings
    from pydantic_ai.settings import ModelSettings

try:
    from pydantic_ai.messages import ModelRequest, UserPromptPart
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")


def invoke_agent_span(
    user_prompt: "Optional[Union[str, Sequence[UserContent]]]",
    agent: "Optional[Agent]",
    model_settings: "Optional[Union[ModelSettings, RealtimeModelSettings]]",
) -> "Span":
    """Create a span for invoking the agent."""
    # Determine agent name for span
    name = "agent"
    if agent and getattr(agent, "name", None):
        name = agent.name

    span = sentry_sdk.start_span(
        name=f"invoke_agent {name}",
        attributes={
            ATTRIBUTE.SENTRY_OP: OP.GEN_AI_INVOKE_AGENT,
            ATTRIBUTE.SENTRY_ORIGIN: SPAN_ORIGIN,
            ATTRIBUTE.GEN_AI_OPERATION_NAME: "invoke_agent",
        },
    )

    _set_agent_data(span, agent)

    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        return span

    if user_prompt is None:
        return span

    otel_messages = None
    with capture_internal_exceptions():
        otel_messages = OTEL_INSTRUMENTATION_SETTINGS.messages_to_otel_messages(
            [ModelRequest(parts=[UserPromptPart(user_prompt)])]
        )

    if otel_messages is None:
        return span

    for message in otel_messages:
        for part in message["parts"]:
            if part["type"] != "thinking":
                continue
            part["type"] = "reasoning"  # type: ignore[typeddict-item]

    span.set_attribute(ATTRIBUTE.GEN_AI_INPUT_MESSAGES, json.dumps(otel_messages))

    return span


def update_invoke_agent_span(
    span: "Span",
    result: "Any",
) -> None:
    """Update and close the invoke agent span."""
    if not span or not result:
        return

    if sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        instructions = _get_system_instructions(result.all_messages())
        if instructions is not None:
            span.set_attribute(
                ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS,
                json.dumps([{"type": "text", "content": instructions}]),
            )

    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]:
        return

    otel_messages = None
    with capture_internal_exceptions():
        otel_messages = OTEL_INSTRUMENTATION_SETTINGS.messages_to_otel_messages(
            [result.response]
        )

    if otel_messages is None:
        return

    for message in otel_messages:
        for part in message["parts"]:
            if part["type"] != "thinking":
                continue
            part["type"] = "reasoning"  # type: ignore[typeddict-item]

    span.set_attribute(ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES, json.dumps(otel_messages))
