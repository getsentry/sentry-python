from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE_NAMES

import sentry_sdk
from sentry_sdk.ai.utils import (
    normalize_message_roles,
    set_data_normalized,
)
from sentry_sdk.consts import OP
from sentry_sdk.traces import Span
from sentry_sdk.utils import safe_serialize

from ..consts import SPAN_ORIGIN

if TYPE_CHECKING:
    from typing import Any, Optional

    import agents


def invoke_agent_span(
    context: "agents.RunContextWrapper", agent: "agents.Agent", kwargs: "dict[str, Any]"
) -> "Span":
    client_options = sentry_sdk.get_client().options

    span = sentry_sdk.start_span(
        name=f"invoke_agent {agent.name}",
        attributes={
            ATTRIBUTE_NAMES.SENTRY_OP: OP.GEN_AI_INVOKE_AGENT,
            ATTRIBUTE_NAMES.SENTRY_ORIGIN: SPAN_ORIGIN,
            ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "invoke_agent",
        },
    )

    if client_options["data_collection"]["gen_ai"]["inputs"]:
        messages = []
        if agent.instructions:
            message = (
                agent.instructions
                if isinstance(agent.instructions, str)
                else safe_serialize(agent.instructions)
            )
            messages.append(
                {
                    "content": [{"text": message, "type": "text"}],
                    "role": "system",
                }
            )

        original_input = kwargs.get("original_input")
        if original_input is not None:
            message = (
                original_input
                if isinstance(original_input, str)
                else safe_serialize(original_input)
            )
            messages.append(
                {
                    "content": [{"text": message, "type": "text"}],
                    "role": "user",
                }
            )

        if len(messages) > 0:
            normalized_messages = normalize_message_roles(messages)
            set_data_normalized(
                span,
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
                normalized_messages,
                unpack=False,
            )

    span.set_attribute(ATTRIBUTE_NAMES.GEN_AI_AGENT_NAME, agent.name)

    return span


def update_invoke_agent_span(
    span: "Span",
    agent: "Optional[agents.Agent]",
    output: "Any" = None,
) -> None:
    client = sentry_sdk.get_client()
    if client.options["data_collection"]["gen_ai"]["outputs"]:
        set_data_normalized(
            span, ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT, output, unpack=False
        )

    # Add conversation ID from agent
    conv_id = getattr(agent, "_sentry_conversation_id", None)
    if conv_id:
        span.set_attribute(ATTRIBUTE_NAMES.GEN_AI_CONVERSATION_ID, conv_id)
