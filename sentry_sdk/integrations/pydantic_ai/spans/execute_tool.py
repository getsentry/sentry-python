from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.traces import Span
from sentry_sdk.utils import safe_serialize

from ..consts import SPAN_ORIGIN
from ..utils import _set_agent_data

if TYPE_CHECKING:
    from typing import Any, Optional

    from pydantic_ai import Agent
    from pydantic_ai._tool_manager import ToolDefinition  # type: ignore

try:
    from pydantic_ai.messages import ToolReturn
except ImportError:
    ToolReturn = None  # type: ignore[misc,assignment]


def execute_tool_span(
    tool_name: str,
    tool_args: "dict[str, Any]",
    agent: "Optional[Agent[Any, Any]]",
    tool_definition: "ToolDefinition",
) -> "Span":
    """Create a span for tool execution.

    Args:
        tool_name: The name of the tool being executed
        tool_args: The arguments passed to the tool
        agent: The agent executing the tool
        tool_definition: The definition of the tool, if available
    """
    span = sentry_sdk.start_span(
        name=f"execute_tool {tool_name}",
        attributes={
            ATTRIBUTE.SENTRY_OP: OP.GEN_AI_EXECUTE_TOOL,
            ATTRIBUTE.SENTRY_ORIGIN: SPAN_ORIGIN,
            ATTRIBUTE.GEN_AI_OPERATION_NAME: "execute_tool",
            ATTRIBUTE.GEN_AI_TOOL_NAME: tool_name,
        },
    )

    if tool_definition is not None and hasattr(tool_definition, "description"):
        span.set_attribute(
            ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION,
            tool_definition.description,
        )

    _set_agent_data(span, agent)

    if (
        not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]
        or tool_args is None
    ):
        return span

    span.set_attribute(ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS, safe_serialize(tool_args))

    return span


def update_execute_tool_span(span: "Span", result: "Any") -> None:
    """Update the execute tool span with the result."""
    if not span:
        return

    # The rest of a ToolReturn isn't part of the tool result: the model never sees
    # its metadata and gets its content as a separate user message.
    if ToolReturn is not None and isinstance(result, ToolReturn):
        result = result.return_value

    if (
        not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]
        or result is None
    ):
        return

    span.set_attribute(ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT, safe_serialize(result))
