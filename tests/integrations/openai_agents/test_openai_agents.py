import asyncio
import json
import logging
import os
from unittest import mock
from unittest.mock import MagicMock, patch

import agents
import httpx
import pytest
from agents import (
    Agent,
    ModelResponse,
    ModelSettings,
    RunHooks,
    Usage,
)
from agents.computer import Computer
from agents.exceptions import ModelBehaviorError
from agents.items import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)
from agents.models.openai_responses import OpenAIResponsesModel
from agents.tool import HostedMCPTool
from openai import AsyncOpenAI, InternalServerError
from openai.types.responses.tool_param import CodeInterpreter, ImageGeneration
from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.integrations import DidNotEnable

try:
    from agents import (
        CodeInterpreterTool,
        ComputerTool,
        FileSearchTool,
        HostedMCPTool,
        ImageGenerationTool,
        LocalShellTool,
        WebSearchTool,
    )
except ImportError:
    raise DidNotEnable("OpenAI Agents not installed")

try:
    from agents import ApplyPatchTool, ShellTool
except ImportError:
    ShellTool = None  # type: ignore[assignment, misc]
    ApplyPatchTool = None  # type: ignore[assignment, misc]

try:
    from agents import ToolSearchTool
except ImportError:
    ToolSearchTool = None  # type: ignore[assignment, misc]

try:
    from agents import CustomTool
except ImportError:
    CustomTool = None  # type: ignore[assignment, misc]

try:
    from agents import ProgrammaticToolCallingTool
except ImportError:
    ProgrammaticToolCallingTool = None  # type: ignore[assignment, misc]


from typing import Any, cast

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.openai_agents import OpenAIAgentsIntegration
from sentry_sdk.integrations.openai_agents.utils import _set_input_data, safe_serialize
from sentry_sdk.integrations.stdlib import StdlibIntegration
from sentry_sdk.utils import package_version

OPENAI_VERSION = package_version("openai")

from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseTextDeltaEvent,
    ResponseUsage,
)
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
)

test_run_config = agents.RunConfig(tracing_disabled=True)


@pytest.fixture
def sync_event_loop():
    # agents.Runner.run_sync() in openai-agents v0.0.19 calls
    # asyncio.get_event_loop(), which on Python 3.12+ no longer auto-creates
    # a loop when none is set on the thread.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield loop
    finally:
        loop.close()
        asyncio.set_event_loop(None)


EXAMPLE_RESPONSE = Response(
    id="chat-id",
    output=[
        ResponseOutputMessage(
            id="message-id",
            content=[
                ResponseOutputText(
                    annotations=[],
                    text="the model response",
                    type="output_text",
                ),
            ],
            role="assistant",
            status="completed",
            type="message",
        ),
    ],
    parallel_tool_calls=False,
    tool_choice="none",
    tools=[],
    created_at=10000000,
    model="response-model-id",
    object="response",
    usage=ResponseUsage(
        input_tokens=20,
        input_tokens_details=InputTokensDetails(
            cached_tokens=5,
            cache_write_tokens=0,
        ),
        output_tokens=10,
        output_tokens_details=OutputTokensDetails(
            reasoning_tokens=8,
        ),
        total_tokens=30,
    ),
)


@pytest.fixture
def mock_usage():
    return Usage(
        requests=1,
        input_tokens=10,
        output_tokens=20,
        total_tokens=30,
        input_tokens_details=InputTokensDetails(
            cached_tokens=0,
            cache_write_tokens=0,
        ),
        output_tokens_details=OutputTokensDetails(reasoning_tokens=5),
    )


@pytest.fixture
def test_agent():
    """Create a real Agent instance for testing."""
    return Agent(
        name="test_agent",
        instructions="You are a helpful test assistant.",
        model="gpt-4",
        model_settings=ModelSettings(
            max_tokens=100,
            temperature=0.7,
            top_p=1.0,
            presence_penalty=0.0,
            frequency_penalty=0.0,
        ),
    )


@pytest.fixture
def test_agent_with_instructions():
    def inner(instructions):
        """Create a real Agent instance for testing."""
        return Agent(
            name="test_agent",
            instructions=instructions,
            model="gpt-4",
            model_settings=ModelSettings(
                max_tokens=100,
                temperature=0.7,
                top_p=1.0,
                presence_penalty=0.0,
                frequency_penalty=0.0,
            ),
        )

    return inner


@pytest.fixture
def test_agent_custom_model():
    """Create a real Agent instance for testing."""
    return Agent(
        name="test_agent_custom_model",
        instructions="You are a helpful test assistant.",
        # the model could be agents.OpenAIChatCompletionsModel()
        model="my-custom-model",
        model_settings=ModelSettings(
            max_tokens=100,
            temperature=0.7,
            top_p=1.0,
            presence_penalty=0.0,
            frequency_penalty=0.0,
        ),
    )


class DummyEditor:
    def create_file(self, operation):
        return None

    def update_file(self, operation):
        return None

    def delete_file(self, operation):
        return None


class TrackingComputer(Computer):
    def __init__(self):
        self.calls = []

    @property
    def environment(self):
        return "mac"

    @property
    def dimensions(self):
        return (1, 1)

    def screenshot(self):
        self.calls.append("screenshot")
        return "img"

    def click(self, _x, _y, _button):
        self.calls.append("click")

    def double_click(self, _x, _y):
        self.calls.append("double_click")

    def scroll(self, _x, _y, _scroll_x, _scroll_y):
        self.calls.append("scroll")

    def type(self, _text):
        self.calls.append("type")

    def wait(self):
        self.calls.append("wait")

    def move(self, _x, _y):
        self.calls.append("move")

    def keypress(self, _keys):
        self.calls.append("keypress")

    def drag(self, _path):
        self.calls.append("drag")


@pytest.mark.asyncio
async def test_tool_definitions(
    sentry_init,
    capture_items,
    test_agent,
    nonstreaming_responses_model_response,
    get_model_response,
):
    """
    Verifies that the `gen_ai.tool.definitions` attribute is set.
    Provides one instance of each tool type to an agent.
    """
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)

    def some_function(a: str, b: list[int]) -> str:
        return "hello"

    tools = [
        WebSearchTool(),
        FileSearchTool(vector_store_ids=[]),
        ComputerTool(computer=TrackingComputer()),
        HostedMCPTool(
            tool_config=cast(
                Any,
                {
                    "type": "mcp",
                    "server_label": "docs_server",
                    "server_url": "https://example.com/mcp",
                },
            )
        ),
        ImageGenerationTool(
            tool_config=cast(
                ImageGeneration, {"type": "image_generation", "model": "gpt-image-1"}
            )
        ),
        CodeInterpreterTool(
            tool_config=cast(
                CodeInterpreter, {"type": "code_interpreter", "container": "python"}
            )
        ),
        LocalShellTool(executor=lambda req: "ok"),
    ]

    expected_available_tools = [
        {"type": "web_search", "name": "web_search"},
        {"type": "file_search", "name": "file_search"},
        {"type": "computer", "name": "computer_use_preview"},
        {"type": "mcp", "name": "hosted_mcp"},
        {"type": "image_generation", "name": "image_generation"},
        {"type": "code_interpreter", "name": "code_interpreter"},
        {"type": "local_shell", "name": "local_shell"},
    ]

    if CustomTool is not None:
        tools.append(
            CustomTool(
                name="custom",
                description="Custom tool",
                on_invoke_tool=lambda _context, _input: "ok",
            )
        )
        expected_available_tools.append(
            {"type": "custom", "name": "custom", "description": "Custom tool"},
        )

    if ApplyPatchTool is not None:
        tools.append(ApplyPatchTool(editor=DummyEditor()))
        expected_available_tools.append(
            {"type": "apply_patch", "name": "apply_patch"},
        )

    if ShellTool is not None:
        tools.append(ShellTool(executor=lambda req: "ok"))
        expected_available_tools.append(
            {"type": "shell", "name": "shell"},
        )

    if ToolSearchTool is not None:
        tools.append(agents.function_tool(some_function, defer_loading=True))
        tools.append(ToolSearchTool())
        expected_available_tools.append(
            {
                "type": "function",
                "name": "some_function",
                "description": "",
                "parameters": {
                    "properties": {
                        "a": {"title": "A", "type": "string"},
                        "b": {
                            "items": {"type": "integer"},
                            "title": "B",
                            "type": "array",
                        },
                    },
                    "required": ["a", "b"],
                    "title": "some_function_args",
                    "type": "object",
                    "additionalProperties": False,
                },
            },
        )
        expected_available_tools.append(
            {"type": "tool_search", "name": "tool_search"},
        )

    if ProgrammaticToolCallingTool is not None:
        tools.append(ProgrammaticToolCallingTool())
        expected_available_tools.append(
            {"type": "programmatic_tool_calling", "name": "programmatic_tool_calling"},
        )

    agent = test_agent.clone(model=model, tools=tools)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                }
            },
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent,
            "Test input",
            run_config=test_run_config,
        )

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    assert (
        json.loads(ai_client_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_DEFINITIONS])
        == expected_available_tools
    )


@pytest.mark.asyncio
async def test_agent_invocation_span_no_sensitive_data(
    sentry_init,
    capture_items,
    test_agent,
    nonstreaming_responses_model_response,
    get_model_response,
):
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )

    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": False,
                    "outputs": False,
                }
            },
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    invoke_agent_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_INVOKE_AGENT
    )
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    assert invoke_agent_span["name"] == "invoke_agent test_agent"

    assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in invoke_agent_span["attributes"]
    assert ATTRIBUTE.GEN_AI_REQUEST_MESSAGES not in invoke_agent_span["attributes"]
    assert ATTRIBUTE.GEN_AI_RESPONSE_TEXT not in invoke_agent_span["attributes"]

    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME]
        == "invoke_agent"
    )
    assert invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"

    assert ai_client_span["name"] == "chat gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instructions,input,expected_system_instructions,expected_request_messages",
    [
        (
            None,
            ("Test input"),
            None,
            [
                {
                    "content": [{"text": "Test input", "type": "text"}],
                    "role": "user",
                },
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            ("Test input"),
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
            ],
            [
                {
                    "content": [{"text": "Test input", "type": "text"}],
                    "role": "user",
                },
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "role": "system",
                    "content": "You are a helpful assistant.",
                },
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "type": "message",
                    "role": "system",
                    "content": "You are a helpful assistant.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "role": "system",
                    "content": [
                        {"type": "input_text", "text": "You are a helpful assistant."},
                        {"type": "input_text", "text": "Be concise and clear."},
                    ],
                },
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
                {"type": "text", "content": "Be concise and clear."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "type": "message",
                    "role": "system",
                    "content": [
                        {"type": "input_text", "text": "You are a helpful assistant."},
                        {"type": "input_text", "text": "Be concise and clear."},
                    ],
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
                {"type": "text", "content": "Be concise and clear."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
    ],
)
async def test_agent_invocation_span(
    sentry_init,
    capture_items,
    test_agent_with_instructions,
    nonstreaming_responses_model_response,
    instructions,
    input,
    expected_system_instructions,
    expected_request_messages,
    get_model_response,
):
    """
    Test that the integration creates spans for agent invocations.
    """
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent_with_instructions(instructions).clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent,
            input,
            run_config=test_run_config,
        )

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span, invoke_agent_span = spans

    assert invoke_agent_span["name"] == "invoke_agent test_agent"

    if expected_system_instructions is None:
        assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in ai_client_span["attributes"]
    else:
        assert ai_client_span["attributes"][
            ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS
        ] == safe_serialize(expected_system_instructions)

    assert (
        json.loads(ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES])
        == expected_request_messages
    )

    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_TEXT]
        == "Hello, how can I help you?"
    )

    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME]
        == "invoke_agent"
    )
    assert invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"

    assert ai_client_span["name"] == "chat gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0


@pytest.mark.asyncio
async def test_client_span_custom_model(
    sentry_init,
    capture_items,
    test_agent_custom_model,
    nonstreaming_responses_model_response,
    get_model_response,
):
    """
    Test that the integration uses the correct model name if a custom model is used.
    """

    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="my-custom-model", openai_client=client)
    agent = test_agent_custom_model.clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    assert ai_client_span["name"] == "chat my-custom-model"
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL]
        == "my-custom-model"
    )


def test_agent_invocation_span_sync_no_sensitive_data(
    sentry_init,
    capture_items,
    test_agent,
    nonstreaming_responses_model_response,
    get_model_response,
    sync_event_loop,
):
    """
    Test that the integration creates spans for agent invocations.
    """
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": False,
                    "outputs": False,
                }
            },
        )

        items = capture_items("span")

        result = agents.Runner.run_sync(agent, "Test input", run_config=test_run_config)

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    invoke_agent_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_INVOKE_AGENT
    )
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    assert invoke_agent_span["name"] == "invoke_agent test_agent"
    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME]
        == "invoke_agent"
    )
    assert invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"

    assert ai_client_span["name"] == "chat gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0

    assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in invoke_agent_span["attributes"]


@pytest.mark.parametrize(
    "instructions,input,expected_system_instructions,expected_request_messages",
    [
        (
            None,
            ("Test input"),
            None,
            [
                {
                    "content": [{"text": "Test input", "type": "text"}],
                    "role": "user",
                },
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            ("Test input"),
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
            ],
            [
                {
                    "content": [{"text": "Test input", "type": "text"}],
                    "role": "user",
                },
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "role": "system",
                    "content": "You are a helpful assistant.",
                },
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "type": "message",
                    "role": "system",
                    "content": "You are a helpful assistant.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "role": "system",
                    "content": [
                        {"type": "input_text", "text": "You are a helpful assistant."},
                        {"type": "input_text", "text": "Be concise and clear."},
                    ],
                },
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
                {"type": "text", "content": "Be concise and clear."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
        (
            "You are a coding assistant that talks like a pirate.",
            [
                {
                    "type": "message",
                    "role": "system",
                    "content": [
                        {"type": "input_text", "text": "You are a helpful assistant."},
                        {"type": "input_text", "text": "Be concise and clear."},
                    ],
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "message",
                    "role": "user",
                    "content": "Test input",
                },
            ],
            [
                {
                    "type": "text",
                    "content": "You are a coding assistant that talks like a pirate.",
                },
                {"type": "text", "content": "You are a helpful assistant."},
                {"type": "text", "content": "Be concise and clear."},
            ],
            [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Message demonstrating the absence of truncation.",
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
            ],
        ),
    ],
)
def test_agent_invocation_span_sync(
    sentry_init,
    capture_items,
    test_agent_with_instructions,
    nonstreaming_responses_model_response,
    instructions,
    input,
    expected_system_instructions,
    expected_request_messages,
    get_model_response,
    sync_event_loop,
):
    """
    Test that the integration creates spans for agent invocations.
    """
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent_with_instructions(instructions).clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        result = agents.Runner.run_sync(
            agent,
            input,
            run_config=test_run_config,
        )

        assert result is not None
        assert result.final_output == "Hello, how can I help you?"

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span, invoke_agent_span = spans

    assert invoke_agent_span["name"] == "invoke_agent test_agent"
    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME]
        == "invoke_agent"
    )
    assert invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"

    assert ai_client_span["name"] == "chat gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0

    if expected_system_instructions is None:
        assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in ai_client_span["attributes"]
    else:
        assert ai_client_span["attributes"][
            ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS
        ] == safe_serialize(expected_system_instructions)

    assert (
        json.loads(ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES])
        == expected_request_messages
    )


@pytest.mark.parametrize("user_hooks", [True, False])
@pytest.mark.asyncio
async def test_tool_execution_span(
    sentry_init,
    capture_items,
    test_agent,
    simple_test_tool,
    get_model_response,
    nonstreaming_responses_tool_call_model_responses,
    user_hooks,
):
    """
    Test tool execution span creation with `AgentRunner.run()`.
    """

    # Create agent with the tool
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent_with_tool = test_agent.clone(tools=[simple_test_tool], model=model)

    responses = nonstreaming_responses_tool_call_model_responses(
        tool_name="simple_test_tool",
        arguments='{"message": "hello"}',
        response_model="gpt-4",
        response_text="Task completed using the tool",
        response_ids=iter(["resp_tool_123", "resp_final_123"]),
        usages=iter(
            [
                ResponseUsage(
                    input_tokens=10,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=5,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=15,
                ),
                ResponseUsage(
                    input_tokens=15,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=10,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=25,
                ),
            ]
        ),
    )
    tool_response = get_model_response(
        next(responses),
        serialize_pydantic=True,
    )
    final_response = get_model_response(
        next(responses),
        serialize_pydantic=True,
    )
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        side_effect=[tool_response, final_response],
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        await agents.Runner.run(
            agent_with_tool,
            "Please use the simple test tool",
            run_config=test_run_config,
            hooks=RunHooks() if user_hooks else None,
        )

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    agent_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_INVOKE_AGENT
    )
    ai_client_span1, ai_client_span2 = (
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.GEN_AI_CHAT
    )
    tool_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_EXECUTE_TOOL
    )

    available_tool = {
        "name": "simple_test_tool",
        "description": "A simple tool",
        "parameters": {
            "properties": {"message": {"title": "Message", "type": "string"}},
            "required": ["message"],
            "title": "simple_test_tool_args",
            "type": "object",
            "additionalProperties": False,
        },
    }

    assert agent_span["name"] == "invoke_agent test_agent"
    assert agent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.openai_agents"
    assert agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "invoke_agent"

    assert ai_client_span1["name"] == "chat gpt-4"
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"

    ai_client_span1_available_tool = json.loads(
        ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_TOOL_DEFINITIONS]
    )[0]

    assert all(
        ai_client_span1_available_tool[k] == v for k, v in available_tool.items()
    )

    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span1["attributes"][
        ATTRIBUTE.GEN_AI_REQUEST_MESSAGES
    ] == safe_serialize(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Please use the simple test tool"}
                ],
            },
        ]
    )
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10
    assert (
        ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS]
        == 0
    )
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 5
    assert (
        ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS]
        == 0
    )
    assert ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 15

    tool_call = {
        "arguments": '{"message": "hello"}',
        "call_id": "call_123",
        "name": "simple_test_tool",
        "type": "function_call",
        "id": "call_123",
        "status": None,
    }

    if OPENAI_VERSION >= (2, 25, 0):
        tool_call["namespace"] = None

    parsed_tool_calls = json.loads(
        ai_client_span1["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_TOOL_CALLS]
    )
    assert len(parsed_tool_calls) == 1
    assert tool_call.items() <= parsed_tool_calls[0].items()

    assert tool_span["name"] == "execute_tool simple_test_tool"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "execute_tool"

    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION] == "A simple tool"
    assert (
        tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS]
        == '{"message": "hello"}'
    )
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "simple_test_tool"
    assert (
        tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT]
        == "Tool executed with: hello"
    )
    assert ai_client_span2["name"] == "chat gpt-4"
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"

    ai_client_span2_available_tool = json.loads(
        ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_TOOL_DEFINITIONS]
    )[0]

    assert all(
        ai_client_span2_available_tool[k] == v for k, v in available_tool.items()
    )

    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS] == 100
    assert ai_client_span2["attributes"][
        ATTRIBUTE.GEN_AI_REQUEST_MESSAGES
    ] == safe_serialize(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Please use the simple test tool"}
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {
                        "arguments": '{"message": "hello"}',
                        "call_id": "call_123",
                        "name": "simple_test_tool",
                        "type": "function_call",
                        "id": "call_123",
                    }
                ],
            },
            {
                "role": "tool",
                "content": [
                    {
                        "call_id": "call_123",
                        "output": "Tool executed with: hello",
                        "type": "function_call_output",
                    }
                ],
            },
        ]
    )
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "gpt-4"
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE] == 0.7
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 1.0
    assert (
        ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_TEXT]
        == "Task completed using the tool"
    )
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "openai"
    assert (
        ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS]
        == 0
    )
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 15
    assert (
        ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS]
        == 0
    )
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert ai_client_span2["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 25


@pytest.mark.parametrize("user_hooks", [True, False])
@pytest.mark.asyncio
async def test_run_streamed_tool_execution_span(
    sentry_init,
    capture_items,
    test_agent,
    simple_test_tool,
    get_model_response,
    async_iterator,
    server_side_event_chunks,
    streaming_responses_tool_call_model_responses,
    user_hooks,
):
    """
    Test tool execution span creation with `AgentRunner.run_streamed()`.
    """

    # Create agent with the tool
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent_with_tool = test_agent.clone(tools=[simple_test_tool], model=model)

    responses = streaming_responses_tool_call_model_responses(
        tool_name="simple_test_tool",
        arguments='{"message": "hello"}',
        response_model="gpt-4",
        response_text="Task completed using the tool",
        response_ids=iter(["resp_tool_123", "resp_final_123"]),
        usages=iter(
            [
                ResponseUsage(
                    input_tokens=10,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=5,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=15,
                ),
                ResponseUsage(
                    input_tokens=15,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=10,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=25,
                ),
            ]
        ),
    )

    request_headers = {
        "X-Stainless-Raw-Response": "stream",
    }

    tool_response = get_model_response(
        async_iterator(server_side_event_chunks(next(responses))),
        request_headers=request_headers,
    )
    final_response = get_model_response(
        async_iterator(server_side_event_chunks(next(responses))),
        request_headers=request_headers,
    )
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        side_effect=[tool_response, final_response],
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        result = agents.Runner.run_streamed(
            agent_with_tool,
            "Please use the simple test tool",
            run_config=test_run_config,
            hooks=RunHooks() if user_hooks else None,
        )

        async for event in result.stream_events():
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    agent_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_INVOKE_AGENT
    )
    tool_span = next(
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.GEN_AI_EXECUTE_TOOL
    )

    assert agent_span["name"] == "invoke_agent test_agent"
    assert agent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.openai_agents"
    assert agent_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert agent_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "invoke_agent"

    assert tool_span["name"] == "execute_tool simple_test_tool"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_AGENT_NAME] == "test_agent"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "execute_tool"

    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION] == "A simple tool"
    assert (
        tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS]
        == '{"message": "hello"}'
    )
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "simple_test_tool"
    assert (
        tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT]
        == "Tool executed with: hello"
    )


@pytest.fixture
def run_tool_agent(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
    nonstreaming_responses_tool_call_model_responses,
):
    async def inner(tool, run_kwargs=None, **init_kwargs):
        client = AsyncOpenAI(api_key="test-key")
        model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
        agent_with_tool = test_agent.clone(tools=[tool], model=model)

        responses = nonstreaming_responses_tool_call_model_responses(
            tool_name=tool.name,
            arguments='{"message": "hello"}',
            response_model="gpt-4",
            response_text="Task completed using the tool",
            response_ids=iter(["resp_tool_123", "resp_final_123"]),
            usages=iter(
                [
                    ResponseUsage(
                        input_tokens=10,
                        input_tokens_details=InputTokensDetails(
                            cached_tokens=0,
                            cache_write_tokens=0,
                        ),
                        output_tokens=5,
                        output_tokens_details=OutputTokensDetails(
                            reasoning_tokens=0,
                        ),
                        total_tokens=15,
                    ),
                    ResponseUsage(
                        input_tokens=15,
                        input_tokens_details=InputTokensDetails(
                            cached_tokens=0,
                            cache_write_tokens=0,
                        ),
                        output_tokens=10,
                        output_tokens_details=OutputTokensDetails(
                            reasoning_tokens=0,
                        ),
                        total_tokens=25,
                    ),
                ]
            ),
        )
        tool_response = get_model_response(
            next(responses),
            serialize_pydantic=True,
        )
        final_response = get_model_response(
            next(responses),
            serialize_pydantic=True,
        )

        with patch.object(
            agent_with_tool.model._client._client,
            "send",
            side_effect=[tool_response, final_response],
        ) as _:
            sentry_init(
                integrations=[OpenAIAgentsIntegration()],
                disabled_integrations=[StdlibIntegration],
                traces_sample_rate=1.0,
                **init_kwargs,
            )

            items = capture_items("span")
            events = None

            await agents.Runner.run(
                agent_with_tool,
                "Please use the tool",
                run_config=test_run_config,
                **(run_kwargs or {}),
            )
        sentry_sdk.flush()
        tool_span = next(
            item.payload
            for item in items
            if item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP)
            == OP.GEN_AI_EXECUTE_TOOL
        )
        return tool_span, tool_span["attributes"]

        (transaction,) = events
        tool_span = next(
            span
            for span in transaction["spans"]
            if span["op"] == OP.GEN_AI_EXECUTE_TOOL
        )
        return tool_span, tool_span["data"]

    return inner


@pytest.fixture
def simple_test_tool():
    @agents.function_tool
    def simple_test_tool(message: str) -> str:
        """A simple tool"""
        return f"Tool executed with: {message}"

    return simple_test_tool


@pytest.mark.parametrize(
    "data_collection,expect_input,expect_output",
    [
        pytest.param(
            {"gen_ai": {"inputs": True, "outputs": False}},
            True,
            False,
            id="gen-ai-only-inputs-enabled",
        ),
        pytest.param(
            {"gen_ai": {"inputs": False, "outputs": True}},
            False,
            True,
            id="gen-ai-only-outputs-enabled",
        ),
    ],
)
@pytest.mark.asyncio
async def test_tool_execution_span_data_collection(
    run_tool_agent,
    simple_test_tool,
    data_collection,
    expect_input,
    expect_output,
):
    init_kwargs = {}
    if data_collection is not None:
        init_kwargs["data_collection"] = data_collection

    _, tool_span_data = await run_tool_agent(
        simple_test_tool,
        **init_kwargs,
    )

    if expect_input:
        assert (
            tool_span_data[ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS]
            == '{"message": "hello"}'
        )
    else:
        assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS not in tool_span_data

    if expect_output:
        assert (
            tool_span_data[ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT]
            == "Tool executed with: hello"
        )
    else:
        assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in tool_span_data


@pytest.mark.asyncio
async def test_tool_execution_span_non_sensitive_data_always_set(
    run_tool_agent,
    simple_test_tool,
):
    _, tool_span_data = await run_tool_agent(
        simple_test_tool,
        run_kwargs={"conversation_id": "conv_tool_test_456"},
    )

    assert tool_span_data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "simple_test_tool"
    assert tool_span_data[ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION] == "A simple tool"
    assert tool_span_data[ATTRIBUTE.GEN_AI_CONVERSATION_ID] == "conv_tool_test_456"


@pytest.mark.asyncio
async def test_hosted_mcp_tool_propagation_header_streamed(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
    async_iterator,
    server_side_event_chunks,
):
    """
    Test responses API is given trace propagation headers with HostedMCPTool.
    """

    hosted_tool = HostedMCPTool(
        tool_config={
            "type": "mcp",
            "server_label": "test_server",
            "server_url": "http://example.com/",
            "headers": {
                "baggage": "custom=data",
            },
        },
    )

    client = AsyncOpenAI(api_key="z")

    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)

    agent_with_tool = test_agent.clone(
        tools=[hosted_tool],
        model=model,
    )

    sentry_init(
        integrations=[OpenAIAgentsIntegration()],
        traces_sample_rate=1.0,
        release="d08ebdb9309e1b004c6f52202de58a09c2268e42",
    )

    request_headers = {"X-Stainless-Raw-Response": "stream"}

    response = get_model_response(
        async_iterator(
            server_side_event_chunks(
                [
                    ResponseCreatedEvent(
                        response=Response(
                            id="chat-id",
                            output=[],
                            parallel_tool_calls=False,
                            tool_choice="none",
                            tools=[],
                            created_at=10000000,
                            model="response-model-id",
                            object="response",
                        ),
                        type="response.created",
                        sequence_number=0,
                    ),
                    ResponseCompletedEvent(
                        response=Response(
                            id="chat-id",
                            output=[
                                ResponseOutputMessage(
                                    id="message-id",
                                    content=[
                                        ResponseOutputText(
                                            annotations=[],
                                            text="the model response",
                                            type="output_text",
                                        ),
                                    ],
                                    role="assistant",
                                    status="completed",
                                    type="message",
                                ),
                            ],
                            parallel_tool_calls=False,
                            tool_choice="none",
                            tools=[],
                            created_at=10000000,
                            model="response-model-id",
                            object="response",
                            usage=ResponseUsage(
                                input_tokens=20,
                                input_tokens_details=InputTokensDetails(
                                    cached_tokens=5,
                                    cache_write_tokens=0,
                                ),
                                output_tokens=10,
                                output_tokens_details=OutputTokensDetails(
                                    reasoning_tokens=8,
                                ),
                                total_tokens=30,
                            ),
                        ),
                        type="response.completed",
                        sequence_number=1,
                    ),
                ]
            )
        ),
        request_headers=request_headers,
    )
    items = capture_items("span")

    # Patching https://github.com/openai/openai-python/blob/656e3cab4a18262a49b961d41293367e45ee71b9/src/openai/_base_client.py#L1604
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        return_value=response,
    ) as create, mock.patch(
        "sentry_sdk.tracing_utils.Random.randrange", return_value=500000
    ):
        sentry_sdk.continue_trace(
            {"sentry-trace": "01234567890123456789012345678901-0000000000000000"}
        )

        with sentry_sdk.start_span(
            name="/interactions/other-dogs/new-dog",
            attributes={
                ATTRIBUTE.SENTRY_OP: "greeting.sniff",
            },
        ) as span:
            result = agents.Runner.run_streamed(
                agent_with_tool,
                "Please use the simple test tool",
                run_config=test_run_config,
            )

            async for event in result.stream_events():
                pass

        sentry_sdk.flush()
        spans = [item.payload for item in items]

        ai_client_span = next(
            span
            for span in spans
            if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.GEN_AI_CHAT
        )

        args, kwargs = create.call_args

        request = args[0]
        body = json.loads(request.content.decode("utf-8"))
        hosted_mcp_tool = body["tools"][0]

        assert hosted_mcp_tool["headers"][
            "sentry-trace"
        ] == "{trace_id}-{parent_span_id}-{sampled}".format(
            trace_id=span.trace_id,
            parent_span_id=ai_client_span["span_id"],
            sampled=1,
        )

        expected_outgoing_baggage = (
            "custom=data,"
            "sentry-trace_id=01234567890123456789012345678901,"
            "sentry-sample_rand=0.500000,"
            "sentry-environment=production,"
            "sentry-release=d08ebdb9309e1b004c6f52202de58a09c2268e42,"
            "sentry-transaction=/interactions/other-dogs/new-dog,"
            "sentry-sample_rate=1.0,"
            "sentry-sampled=true"
        )

        assert hosted_mcp_tool["headers"]["baggage"] == expected_outgoing_baggage


@pytest.mark.asyncio
async def test_hosted_mcp_tool_propagation_headers(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
):
    """
    Test responses API is given trace propagation headers with HostedMCPTool.
    """

    hosted_tool = HostedMCPTool(
        tool_config={
            "type": "mcp",
            "server_label": "test_server",
            "server_url": "http://example.com/",
            "headers": {
                "baggage": "custom=data",
            },
        },
    )

    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)

    agent_with_tool = test_agent.clone(
        tools=[hosted_tool],
        model=model,
    )

    sentry_init(
        integrations=[OpenAIAgentsIntegration()],
        traces_sample_rate=1.0,
        release="d08ebdb9309e1b004c6f52202de58a09c2268e42",
    )

    response = get_model_response(EXAMPLE_RESPONSE, serialize_pydantic=True)
    items = capture_items("span")

    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        return_value=response,
    ) as send, mock.patch(
        "sentry_sdk.tracing_utils.Random.randrange", return_value=500000
    ):
        sentry_sdk.continue_trace(
            {"sentry-trace": "01234567890123456789012345678901-0000000000000000"}
        )

        with sentry_sdk.start_span(
            name="/interactions/other-dogs/new-dog",
            attributes={
                ATTRIBUTE.SENTRY_OP: "greeting.sniff",
            },
        ) as span:
            await agents.Runner.run(
                agent_with_tool,
                "Please use the simple test tool",
                run_config=test_run_config,
            )

        sentry_sdk.flush()
        spans = [item.payload for item in items]

        ai_client_span = next(
            span
            for span in spans
            if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == OP.GEN_AI_CHAT
        )

        args, kwargs = send.call_args

        request = args[0]
        body = json.loads(request.content.decode("utf-8"))
        hosted_mcp_tool = body["tools"][0]

        assert hosted_mcp_tool["headers"][
            "sentry-trace"
        ] == "{trace_id}-{parent_span_id}-{sampled}".format(
            trace_id=span.trace_id,
            parent_span_id=ai_client_span["span_id"],
            sampled=1,
        )

        expected_outgoing_baggage = (
            "custom=data,"
            "sentry-trace_id=01234567890123456789012345678901,"
            "sentry-sample_rand=0.500000,"
            "sentry-environment=production,"
            "sentry-release=d08ebdb9309e1b004c6f52202de58a09c2268e42,"
            "sentry-transaction=/interactions/other-dogs/new-dog,"
            "sentry-sample_rate=1.0,"
            "sentry-sampled=true"
        )

        assert hosted_mcp_tool["headers"]["baggage"] == expected_outgoing_baggage


@pytest.mark.asyncio
async def test_model_behavior_error(
    sentry_init,
    capture_items,
    test_agent,
    simple_test_tool,
):
    """
    Example raising agents.exceptions.AgentsException before the agent invocation span is complete.
    The mocked API response indicates that "wrong_tool" was called.
    """

    # Create agent with the tool
    agent_with_tool = test_agent.clone(tools=[simple_test_tool])
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch(
        "agents.models.openai_responses.OpenAIResponsesModel.get_response"
    ) as mock_get_response:
        # Create a mock response that includes tool calls
        tool_call = ResponseFunctionToolCall(
            id="call_123",
            call_id="call_123",
            name="wrong_tool",
            type="function_call",
            arguments='{"message": "hello"}',
        )

        tool_response = ModelResponse(
            output=[tool_call],
            usage=Usage(requests=1, input_tokens=10, output_tokens=5, total_tokens=15),
            response_id="resp_tool_123",
        )

        mock_get_response.side_effect = [tool_response]

        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        with pytest.raises(ModelBehaviorError):
            await agents.Runner.run(
                agent_with_tool,
                "Please use the simple test tool",
                run_config=test_run_config,
            )

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    (
        ai_client_span1,
        agent_span,
    ) = spans

    assert agent_span["name"] == "invoke_agent test_agent"
    assert agent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.openai_agents"

    # Error due to unrecognized tool in model response.
    assert agent_span["status"] == "error"


@pytest.mark.asyncio
async def test_run_error_handling(
    sentry_init,
    capture_items,
    test_agent,
):
    """
    Test error handling in agent execution.
    """
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch(
        "agents.models.openai_responses.OpenAIResponsesModel.get_response"
    ) as mock_get_response:
        mock_get_response.side_effect = Exception("Model Error")

        sentry_init(
            integrations=[
                OpenAIAgentsIntegration(),
                LoggingIntegration(event_level=logging.CRITICAL),
            ],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("event", "span")

        with pytest.raises(Exception, match="Model Error"):
            await agents.Runner.run(
                test_agent, "Test input", run_config=test_run_config
            )

    (error_event,) = (item.payload for item in items if item.type == "event")

    assert error_event["exception"]["values"][0]["type"] == "Exception"
    assert error_event["exception"]["values"][0]["value"] == "Model Error"
    assert error_event["exception"]["values"][0]["mechanism"]["type"] == "openai_agents"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    (
        ai_client_span,
        invoke_agent_span,
    ) = spans

    assert invoke_agent_span["name"] == "invoke_agent test_agent"
    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN]
        == "auto.ai.openai_agents"
    )

    assert ai_client_span["name"] == "chat gpt-4"
    assert (
        ai_client_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.openai_agents"
    )
    assert ai_client_span["status"] == "error"


@pytest.mark.asyncio
async def test_run_streamed_error_handling(
    sentry_init,
    capture_items,
    test_agent,
):
    """
    Test error handling in agent execution.
    """
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch(
        "agents.models.openai_responses.OpenAIResponsesModel.stream_response"
    ) as mock_get_response:
        mock_get_response.side_effect = Exception("Model Error")

        sentry_init(
            integrations=[
                OpenAIAgentsIntegration(),
                LoggingIntegration(event_level=logging.CRITICAL),
            ],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("event", "span")

        with pytest.raises(Exception, match="Model Error"):
            result = agents.Runner.run_streamed(
                test_agent, "Test input", run_config=test_run_config
            )

            async for event in result.stream_events():
                pass

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    (
        ai_client_span,
        invoke_agent_span,
    ) = spans

    assert invoke_agent_span["name"] == "invoke_agent test_agent"
    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN]
        == "auto.ai.openai_agents"
    )

    assert ai_client_span["name"] == "chat gpt-4"
    assert (
        ai_client_span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.openai_agents"
    )
    assert ai_client_span["status"] == "error"


@pytest.mark.asyncio
async def test_error_captures_input_data(
    sentry_init,
    capture_items,
    test_agent,
):
    """
    Test that input data is captured even when the API call raises an exception.
    This verifies that _set_input_data is called before the API call.
    """
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    model_request = httpx.Request(
        "POST",
        "/responses",
    )

    response = httpx.Response(
        500,
        request=model_request,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[
                OpenAIAgentsIntegration(),
                LoggingIntegration(event_level=logging.CRITICAL),
            ],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("event", "span")

        with pytest.raises(InternalServerError, match="Error code: 500"):
            await agents.Runner.run(agent, "Test input", run_config=test_run_config)

    (error_event,) = (item.payload for item in items if item.type == "event")

    assert error_event["exception"]["values"][0]["type"] == "InternalServerError"
    assert error_event["exception"]["values"][0]["value"] == "Error code: 500"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    ai_client_span = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ][0]

    assert ai_client_span["name"] == "chat gpt-4"
    assert ai_client_span["status"] == "error"

    assert ATTRIBUTE.GEN_AI_REQUEST_MESSAGES in ai_client_span["attributes"]
    request_messages = safe_serialize(
        [
            {"role": "user", "content": [{"type": "text", "text": "Test input"}]},
        ]
    )
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
        == request_messages
    )


@pytest.mark.asyncio
async def test_span_status_error(
    sentry_init,
    capture_items,
    test_agent,
):
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch(
        "agents.models.openai_responses.OpenAIResponsesModel.get_response"
    ) as mock_get_response:
        mock_get_response.side_effect = ValueError("Model Error")

        sentry_init(
            integrations=[
                OpenAIAgentsIntegration(),
                LoggingIntegration(event_level=logging.CRITICAL),
            ],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("event", "span")

        with pytest.raises(ValueError, match="Model Error"):
            await agents.Runner.run(
                test_agent, "Test input", run_config=test_run_config
            )

    (error,) = (item.payload for item in items if item.type == "event")
    assert error["level"] == "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    assert spans[0]["status"] == "error"


# Test input messages with mixed roles including "ai"
@pytest.mark.parametrize(
    "test_message,expected_role",
    [
        ({"role": "user", "content": "Hello"}, "user"),
        (
            {"role": "ai", "content": "Hi there!"},
            "assistant",
        ),  # Should be mapped to "assistant"
        (
            {"role": "assistant", "content": "How can I help?"},
            "assistant",
        ),  # Should stay "assistant"
    ],
)
def test_openai_agents_message_role_mapping(sentry_init, test_message, expected_role):
    """Test that OpenAI Agents integration properly maps message roles like 'ai' to 'assistant'"""
    sentry_init(
        integrations=[OpenAIAgentsIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    get_response_kwargs = {"input": [test_message]}

    with sentry_sdk.start_span(name="test") as span:
        _set_input_data(span, get_response_kwargs)

    # Verify that messages were processed and roles were mapped

    stored_messages = json.loads(span._attributes[ATTRIBUTE.GEN_AI_REQUEST_MESSAGES])

    # Verify roles were properly mapped
    assert stored_messages[0]["role"] == expected_role


@pytest.mark.asyncio
async def test_tool_execution_error_tracing(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
    nonstreaming_responses_tool_call_model_responses,
):
    """
    Test that tool execution errors are properly tracked via error tracing patch.

    This tests the patch of agents error tracing function to ensure execute_tool
    spans are set to error status when tool execution fails.

    The function location varies by version:
    - Newer versions: agents.util._error_tracing.attach_error_to_current_span
    - Older versions: agents._utils.attach_error_to_current_span
    """

    @agents.function_tool
    def failing_tool(message: str) -> str:
        """A tool that fails"""
        raise ValueError("Tool execution failed")

    # Create agent with the failing tool
    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent_with_tool = test_agent.clone(tools=[failing_tool], model=model)

    responses = nonstreaming_responses_tool_call_model_responses(
        tool_name="failing_tool",
        arguments='{"message": "test"}',
        response_model="gpt-4-0613",
        response_text="An error occurred while running the tool",
        response_ids=iter(["resp_1", "resp_2"]),
        usages=iter(
            [
                ResponseUsage(
                    input_tokens=10,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=5,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=15,
                ),
                ResponseUsage(
                    input_tokens=15,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=10,
                    output_tokens_details=OutputTokensDetails(
                        reasoning_tokens=0,
                    ),
                    total_tokens=25,
                ),
            ]
        ),
    )
    tool_response = get_model_response(
        next(responses),
        serialize_pydantic=True,
    )
    final_response = get_model_response(
        next(responses),
        serialize_pydantic=True,
    )
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        side_effect=[tool_response, final_response],
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )
        items = capture_items("span")

        # Note: The agents library catches tool exceptions internally,
        # so we don't expect this to raise
        await agents.Runner.run(
            agent_with_tool,
            "Please use the failing tool",
            run_config=test_run_config,
        )

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find the execute_tool span
    execute_tool_span = None
    for span in spans:
        description = span.get("name", "")
        if description is not None and description.startswith(
            "execute_tool failing_tool"
        ):
            execute_tool_span = span
            break

    # Verify the execute_tool span was created
    assert execute_tool_span is not None, "execute_tool span was not created"
    assert execute_tool_span["name"] == "execute_tool failing_tool"
    assert execute_tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "failing_tool"

    # Verify error status was set (this is the key test for our patch)
    # The span should be marked as error because the tool execution failed
    assert execute_tool_span["status"] == "error"


@pytest.mark.asyncio
async def test_ai_client_span_includes_response_model(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
):
    """
    Test that ai_client spans (gen_ai.chat) include the response model from the actual API response.
    This verifies we capture the actual model used (which may differ from the requested model).
    """
    client = AsyncOpenAI(api_key="z")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    response = get_model_response(
        Response(
            id="resp_123",
            output=[
                ResponseOutputMessage(
                    id="msg_123",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            text="Hello from GPT-4.1",
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4.1-2025-04-14",
            object="response",
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )
        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    # Verify ai_client span has response model from API response
    assert ai_client_span["name"] == "chat gpt-4"
    assert ATTRIBUTE.GEN_AI_RESPONSE_MODEL in ai_client_span["attributes"]
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4.1-2025-04-14"
    )


@pytest.mark.asyncio
async def test_ai_client_span_finish_reasons_with_chat_completions(
    sentry_init,
    capture_items,
    get_model_response,
):
    from agents import OpenAIChatCompletionsModel
    from openai.types.chat import ChatCompletion, ChatCompletionMessage
    from openai.types.chat.chat_completion import Choice
    from openai.types.completion_usage import CompletionUsage

    client = AsyncOpenAI(api_key="z")
    model = OpenAIChatCompletionsModel(model="gpt-4o-mini", openai_client=client)

    agent = Agent(
        name="chat_completions_finish_reason_agent",
        instructions="Test agent using ChatCompletions",
        model=model,
    )

    completion = ChatCompletion(
        id="chatcmpl_123",
        choices=[
            Choice(
                finish_reason="stop",
                index=0,
                message=ChatCompletionMessage(
                    role="assistant",
                    content="",
                ),
            )
        ],
        created=10000000,
        model="gpt-4o-mini-2024-07-18",
        object="chat.completion",
        usage=CompletionUsage(
            prompt_tokens=15,
            completion_tokens=0,
            total_tokens=15,
        ),
    )

    response = get_model_response(completion, serialize_pydantic=True)
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ):
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4o-mini-2024-07-18"
    )
    assert ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_FINISH_REASONS] == [
        "stop"
    ]
    assert not hasattr(agent, "_sentry_finish_reasons")


@pytest.mark.asyncio
async def test_ai_client_span_response_model_with_chat_completions(
    sentry_init,
    capture_items,
    get_model_response,
):
    """
    Test that response model is captured when using ChatCompletions API (not Responses API).
    This ensures our implementation works with different OpenAI model types.
    """
    # Create agent that uses ChatCompletions model
    client = AsyncOpenAI(api_key="z")
    model = OpenAIResponsesModel(model="gpt-4o-mini", openai_client=client)

    agent = Agent(
        name="chat_completions_agent",
        instructions="Test agent using ChatCompletions",
        model=model,
    )

    response = get_model_response(
        Response(
            id="resp_123",
            output=[
                ResponseOutputMessage(
                    id="msg_123",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            text="Response from model",
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4o-mini-2024-07-18",
            object="response",
            usage=ResponseUsage(
                input_tokens=15,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=25,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=40,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    # Verify response model from API response is captured
    assert ATTRIBUTE.GEN_AI_RESPONSE_MODEL in ai_client_span["attributes"]
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4o-mini-2024-07-18"
    )


@pytest.mark.asyncio
async def test_invoke_agent_span_includes_response_model(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
):
    """
    Test that invoke_agent spans include the response model from the API response.
    """
    client = AsyncOpenAI(api_key="z")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    response = get_model_response(
        Response(
            id="resp_123",
            output=[
                ResponseOutputMessage(
                    id="msg_123",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            text="Response from model",
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4.1-2025-04-14",
            object="response",
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent, "Test input", run_config=test_run_config
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    # Also verify ai_client span has it
    assert ATTRIBUTE.GEN_AI_RESPONSE_MODEL in ai_client_span["attributes"]
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4.1-2025-04-14"
    )


@pytest.mark.asyncio
async def test_invoke_agent_span_uses_last_response_model(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
):
    """
    Test that when an agent makes multiple LLM calls (e.g., with tools),
    the invoke_agent span reports the last response model used.
    """

    @agents.function_tool
    def calculator(a: int, b: int) -> int:
        """Add two numbers"""
        return a + b

    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent_with_tool = test_agent.clone(tools=[calculator], model=model)

    first_response = get_model_response(
        Response(
            id="resp_1",
            output=[
                ResponseFunctionToolCall(
                    id="call_123",
                    call_id="call_123",
                    name="calculator",
                    type="function_call",
                    arguments='{"a": 5, "b": 3}',
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4-0613",
            object="response",
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=5,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=0,
                ),
                total_tokens=15,
            ),
        ),
        serialize_pydantic=True,
    )

    second_response = get_model_response(
        Response(
            id="resp_2",
            output=[
                ResponseOutputMessage(
                    id="msg_final",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            text="I'm the specialist and I can help with that!",
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4.1-2025-04-14",
            object="response",
            usage=ResponseUsage(
                input_tokens=20,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=15,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=35,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        side_effect=[first_response, second_response],
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
            data_collection={
                "gen_ai": {
                    "inputs": True,
                    "outputs": True,
                }
            },
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent_with_tool,
            "What is 5 + 3?",
            run_config=test_run_config,
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    first_ai_client_span = spans[0]
    second_ai_client_span = spans[2]  # After tool span

    # Each ai_client span has its own response model from the API
    assert (
        first_ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4-0613"
    )
    assert (
        second_ai_client_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_MODEL]
        == "gpt-4.1-2025-04-14"
    )


@pytest.mark.asyncio
async def test_streaming_span_update_captures_response_data(
    sentry_init, test_agent, mock_usage
):
    """
    Test that update_ai_client_span correctly captures response text,
    usage data, and response model from a streaming response.
    """
    from sentry_sdk.integrations.openai_agents.spans.ai_client import (
        update_ai_client_span,
    )

    sentry_init(
        integrations=[OpenAIAgentsIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create a mock streaming response object (similar to what we'd get from ResponseCompletedEvent)
    mock_streaming_response = MagicMock()
    mock_streaming_response.model = "gpt-4-streaming"
    mock_streaming_response.usage = mock_usage
    mock_streaming_response.output = [
        ResponseOutputMessage(
            id="msg_streaming_123",
            type="message",
            status="completed",
            content=[
                ResponseOutputText(
                    text="Hello from streaming!",
                    type="output_text",
                    annotations=[],
                )
            ],
            role="assistant",
        )
    ]

    # Test the unified update function (works for both streaming and non-streaming)
    with sentry_sdk.start_span(
        attributes={ATTRIBUTE.SENTRY_OP: "gen_ai.chat"}, name="test chat"
    ) as span:
        update_ai_client_span(span, mock_streaming_response)

        # Verify the span data was set correctly
        assert (
            span._attributes[ATTRIBUTE.GEN_AI_RESPONSE_TEXT] == "Hello from streaming!"
        )
        assert span._attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10
        assert span._attributes[ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 20
        assert span._attributes[ATTRIBUTE.GEN_AI_RESPONSE_MODEL] == "gpt-4-streaming"


@pytest.mark.asyncio
async def test_streaming_ttft_on_chat_span(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
    async_iterator,
    server_side_event_chunks,
):
    """
    Test that time-to-first-token (TTFT) is recorded on chat spans during streaming.

    TTFT is triggered by events with a `delta` attribute, which includes:
    - ResponseTextDeltaEvent (text output)
    - ResponseAudioDeltaEvent (audio output)
    - ResponseReasoningTextDeltaEvent (reasoning/thinking)
    - ResponseFunctionCallArgumentsDeltaEvent (function call args)
    - and other delta events...

    Events WITHOUT delta (like ResponseCompletedEvent, ResponseCreatedEvent, etc.)
    should NOT trigger TTFT.
    """
    client = AsyncOpenAI(api_key="z")

    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)

    agent_with_tool = test_agent.clone(
        model=model,
    )

    sentry_init(
        integrations=[OpenAIAgentsIntegration()],
        traces_sample_rate=1.0,
    )

    request_headers = {"X-Stainless-Raw-Response": "stream"}

    response = get_model_response(
        async_iterator(
            server_side_event_chunks(
                [
                    ResponseCreatedEvent(
                        response=Response(
                            id="chat-id",
                            output=[],
                            parallel_tool_calls=False,
                            tool_choice="none",
                            tools=[],
                            created_at=10000000,
                            model="response-model-id",
                            object="response",
                        ),
                        type="response.created",
                        sequence_number=0,
                    ),
                    ResponseTextDeltaEvent(
                        type="response.output_text.delta",
                        item_id="message-id",
                        output_index=0,
                        content_index=0,
                        delta="Hello",
                        logprobs=[],
                        sequence_number=1,
                    ),
                    ResponseTextDeltaEvent(
                        type="response.output_text.delta",
                        item_id="message-id",
                        output_index=0,
                        content_index=0,
                        delta=" world!",
                        logprobs=[],
                        sequence_number=2,
                    ),
                    ResponseCompletedEvent(
                        response=Response(
                            id="chat-id",
                            output=[
                                ResponseOutputMessage(
                                    id="message-id",
                                    content=[
                                        ResponseOutputText(
                                            annotations=[],
                                            text="Hello world!",
                                            type="output_text",
                                        ),
                                    ],
                                    role="assistant",
                                    status="completed",
                                    type="message",
                                ),
                            ],
                            parallel_tool_calls=False,
                            tool_choice="none",
                            tools=[],
                            created_at=10000000,
                            model="response-model-id",
                            object="response",
                            usage=ResponseUsage(
                                input_tokens=20,
                                input_tokens_details=InputTokensDetails(
                                    cached_tokens=5,
                                    cache_write_tokens=0,
                                ),
                                output_tokens=10,
                                output_tokens_details=OutputTokensDetails(
                                    reasoning_tokens=8,
                                ),
                                total_tokens=30,
                            ),
                        ),
                        type="response.completed",
                        sequence_number=3,
                    ),
                ]
            )
        ),
        request_headers=request_headers,
    )
    items = capture_items("span")

    # Patching https://github.com/openai/openai-python/blob/656e3cab4a18262a49b961d41293367e45ee71b9/src/openai/_base_client.py#L1604
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        return_value=response,
    ) as _:
        result = agents.Runner.run_streamed(
            agent_with_tool,
            "Please use the simple test tool",
            run_config=test_run_config,
        )

        async for event in result.stream_events():
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Verify TTFT is recorded on the chat span
    chat_spans = [
        s for s in spans if s["attributes"].get(ATTRIBUTE.SENTRY_OP) == "gen_ai.chat"
    ]
    assert len(chat_spans) >= 1
    chat_span = chat_spans[0]

    assert ATTRIBUTE.GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK in chat_span["attributes"]
    assert chat_span["attributes"].get(ATTRIBUTE.GEN_AI_RESPONSE_STREAMING) is True


@pytest.mark.asyncio
async def test_conversation_id_on_all_spans(
    sentry_init,
    capture_items,
    test_agent,
    nonstreaming_responses_model_response,
    get_model_response,
):
    """
    Test that gen_ai.conversation.id is set on all AI-related spans when passed to Runner.run().
    """

    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent = test_agent.clone(model=model)

    response = get_model_response(
        nonstreaming_responses_model_response(
            message_contents=("Hello, how can I help you?",),
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=4,
                    cache_write_tokens=6,
                ),
                output_tokens=20,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=5,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent.model._client._client,
        "send",
        return_value=response,
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("span")

        result = await agents.Runner.run(
            agent,
            "Test input",
            run_config=test_run_config,
            conversation_id="conv_test_123",
        )

        assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    invoke_agent_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_INVOKE_AGENT
    )
    ai_client_span = next(
        span
        for span in spans
        if span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    )

    # Verify invoke_agent span has conversation_id
    assert (
        invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_CONVERSATION_ID]
        == "conv_test_123"
    )

    # Verify ai_client span has conversation_id
    assert (
        ai_client_span["attributes"][ATTRIBUTE.GEN_AI_CONVERSATION_ID]
        == "conv_test_123"
    )


@pytest.mark.asyncio
async def test_conversation_id_on_tool_span(
    sentry_init,
    capture_items,
    test_agent,
    get_model_response,
):
    """
    Test that gen_ai.conversation.id is set on tool execution spans when passed to Runner.run().
    """

    @agents.function_tool
    def simple_tool(message: str) -> str:
        """A simple tool"""
        return f"Result: {message}"

    client = AsyncOpenAI(api_key="test-key")
    model = OpenAIResponsesModel(model="gpt-4", openai_client=client)
    agent_with_tool = test_agent.clone(tools=[simple_tool], model=model)

    tool_response = get_model_response(
        Response(
            id="call_123",
            output=[
                ResponseFunctionToolCall(
                    id="call_123",
                    call_id="call_123",
                    name="simple_tool",
                    type="function_call",
                    arguments='{"message": "hello"}',
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4",
            object="response",
            usage=ResponseUsage(
                input_tokens=10,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=0,
                    cache_write_tokens=0,
                ),
                output_tokens=5,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=0,
                ),
                total_tokens=15,
            ),
        ),
        serialize_pydantic=True,
    )

    final_response = get_model_response(
        Response(
            id="resp_final_789",
            output=[
                ResponseOutputMessage(
                    id="msg_final",
                    type="message",
                    status="completed",
                    content=[
                        ResponseOutputText(
                            text="Done",
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4",
            object="response",
            usage=ResponseUsage(
                input_tokens=20,
                input_tokens_details=InputTokensDetails(
                    cached_tokens=5,
                    cache_write_tokens=0,
                ),
                output_tokens=10,
                output_tokens_details=OutputTokensDetails(
                    reasoning_tokens=8,
                ),
                total_tokens=30,
            ),
        ),
        serialize_pydantic=True,
    )
    with patch.object(
        agent_with_tool.model._client._client,
        "send",
        side_effect=[tool_response, final_response],
    ) as _:
        sentry_init(
            integrations=[OpenAIAgentsIntegration()],
            disabled_integrations=[StdlibIntegration],
            traces_sample_rate=1.0,
        )

        items = capture_items("span")

        await agents.Runner.run(
            agent_with_tool,
            "Use the tool",
            run_config=test_run_config,
            conversation_id="conv_tool_test_456",
        )

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find the tool span
    tool_span = None
    for span in spans:
        if span.get("name", "").startswith("execute_tool"):
            tool_span = span
            break

    assert tool_span is not None
    # Tool span should have the conversation_id passed to Runner.run()
    assert (
        tool_span["attributes"][ATTRIBUTE.GEN_AI_CONVERSATION_ID]
        == "conv_tool_test_456"
    )
