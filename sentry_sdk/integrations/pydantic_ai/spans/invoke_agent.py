import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.ai.utils import (
    set_data_normalized,
)
from sentry_sdk.consts import OP
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.traces import Span

from ..consts import OTEL_INSTRUMENTATION_SETTINGS, SPAN_ORIGIN
from ..utils import (
    _set_agent_data,
)

if TYPE_CHECKING:
    from typing import Any, Optional, Sequence, Union

    from pydantic_ai import Agent, UserContent
    from pydantic_ai.realtime.settings import RealtimeModelSettings
    from pydantic_ai.settings import ModelSettings

try:
    from pydantic_ai.messages import UserPromptPart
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

    # Add user prompt and system prompts if available and prompts are enabled
    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        return span

    messages = []

    # Add system prompts (both instructions and system_prompt)
    system_texts = []

    if agent:
        system_prompts = getattr(agent, "_system_prompts", None) or []
        for prompt in system_prompts:
            if isinstance(prompt, str):
                system_texts.append(prompt)

        # Check for instructions (stored in _instructions)
        instructions = getattr(agent, "_instructions", None)
        if instructions:
            if isinstance(instructions, str):
                system_texts.append(instructions)
            elif isinstance(instructions, (list, tuple)):
                for instr in instructions:
                    if isinstance(instr, str):
                        system_texts.append(instr)
                    elif callable(instr):
                        # Skip dynamic/callable instructions
                        pass

    # Add all system texts as system messages
    for system_text in system_texts:
        messages.append(
            {
                "content": [{"text": system_text, "type": "text"}],
                "role": "system",
            }
        )

    # Add user prompt
    if user_prompt:
        messages.append(
            {
                "role": "user",
                "parts": UserPromptPart(user_prompt).otel_message_parts(
                    OTEL_INSTRUMENTATION_SETTINGS
                ),
            }
        )

    if messages:
        span.set_attribute(
            ATTRIBUTE.GEN_AI_REQUEST_MESSAGES,
            json.dumps(messages),
        )

    return span


def update_invoke_agent_span(
    span: "Span",
    result: "Any",
) -> None:
    """Update and close the invoke agent span."""
    if not span or not result:
        return

    output = getattr(result, "output", None)

    # Set response text if prompts are enabled
    if (
        not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]
        or not output
    ):
        return

    set_data_normalized(span, ATTRIBUTE.GEN_AI_RESPONSE_TEXT, str(output), unpack=False)
