import itertools
import json
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.traces import Span
from sentry_sdk.utils import event_from_exception

from .consts import PYDANTIC_AI_VERSION

if TYPE_CHECKING:
    from typing import Any, Optional, Union

    from pydantic_ai import Agent
    from pydantic_ai.models import AbstractModel, Model, ModelRequestParameters

    from sentry_sdk._types import ToolDefinition


def _set_agent_data(span: "Span", agent: "Optional[Agent]") -> None:
    """Set agent-related data on a span.

    Args:
        span: The span to set data on
        agent: Agent object
    """
    if agent and hasattr(agent, "name") and agent.name:
        span.set_attribute(ATTRIBUTE.GEN_AI_AGENT_NAME, agent.name)


def _get_model_name(
    model_obj: "Optional[Union[AbstractModel, Model, str]]",
) -> "Optional[str]":
    """Extract model name from a model object.

    Args:
        model_obj: Model object to extract name from

    Returns:
        Model name string or None if not found
    """
    if not model_obj:
        return None

    if hasattr(model_obj, "model_name"):
        return model_obj.model_name
    elif hasattr(model_obj, "name"):
        try:
            return model_obj.name()
        except Exception:
            return str(model_obj)
    elif isinstance(model_obj, str):
        return model_obj
    else:
        return str(model_obj)


def _set_available_tools(
    span: "Span", model_request_parameters: "ModelRequestParameters"
) -> None:
    if not sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
        return

    has_tool_visibility = PYDANTIC_AI_VERSION is not None and PYDANTIC_AI_VERSION >= (
        2,
        26,
    )

    all_tools = itertools.chain(
        model_request_parameters.function_tools or [],
        model_request_parameters.output_tools or [],
    )

    tool_definitions: "list[ToolDefinition]" = []
    for tool in all_tools:
        # See https://github.com/pydantic/pydantic-ai/blob/6e2387547f9c478ea4f796399e025f48d63bc655/pydantic_ai_slim/pydantic_ai/_instrumentation.py#L1033-L1038
        if (
            has_tool_visibility
            and model_request_parameters.visibility_of(tool.name) == "withheld"
        ):
            continue

        tool_definition: "ToolDefinition" = {"type": "function", "name": tool.name}
        if tool.description:
            tool_definition["description"] = tool.description
        if tool.parameters_json_schema:
            tool_definition["parameters"] = tool.parameters_json_schema
        tool_definitions.append(tool_definition)

    if PYDANTIC_AI_VERSION is not None and PYDANTIC_AI_VERSION >= (1, 95):
        server_side_tools = model_request_parameters.native_tools
    else:
        server_side_tools = model_request_parameters.builtin_tools  # type: ignore[attr-defined]
    for server_side_tool in server_side_tools:
        tool_definitions.append({"type": server_side_tool.kind})

    if tool_definitions:
        span.set_attribute(
            ATTRIBUTE.GEN_AI_TOOL_DEFINITIONS, json.dumps(tool_definitions)
        )


def _capture_exception(exc: "Any", handled: bool = False) -> None:
    event, hint = event_from_exception(
        exc,
        mechanism={"type": "pydantic_ai", "handled": handled},
    )
    sentry_sdk.capture_event(event, hint=hint)
