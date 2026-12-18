import asyncio
import json
from collections.abc import Callable, Iterator
from typing import Annotated, Any
from unittest.mock import MagicMock

import pytest
from pydantic import Field
from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.exceptions import ModelRetry, UnexpectedModelBehavior
from pydantic_ai.messages import (
    BinaryContent,
    ImageUrl,
    ModelMessage,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk._types import BLOB_DATA_SUBSTITUTE
from sentry_sdk.integrations.pydantic_ai import PydanticAIIntegration
from sentry_sdk.integrations.pydantic_ai.spans.ai_client import _set_input_messages
from sentry_sdk.integrations.pydantic_ai.spans.utils import _set_usage_data
from sentry_sdk.utils import package_version
from tests.conftest import UnwrappedItem

PYDANTIC_AI_VERSION = package_version("pydantic-ai")


@pytest.fixture
def get_test_agent() -> "Callable[[], Agent[None, str]]":
    def inner() -> "Agent[None, str]":
        """Create a test agent with model settings."""
        return Agent(
            "test",
            name="test_agent",
            system_prompt="You are a helpful test assistant.",
        )

    return inner


@pytest.fixture
def get_test_agent_with_settings() -> "Callable[[], Agent[None, str]]":
    def inner() -> "Agent[None, str]":
        """Create a test agent with explicit model settings."""
        from pydantic_ai import ModelSettings

        return Agent(
            "test",
            name="test_agent_settings",
            system_prompt="You are a test assistant with settings.",
            model_settings=ModelSettings(
                temperature=0.7,
                max_tokens=100,
                top_p=0.9,
            ),
        )

    return inner


@pytest.fixture
def sync_event_loop() -> "Iterator[asyncio.AbstractEventLoop]":
    # Pydantic AI creates an event loop if there is none and doesn't close it in synchronous methods.
    # Run with "-X tracemalloc=25 -W default::ResourceWarning" to reproduce.
    # https://github.com/pydantic/pydantic-ai/commit/a58dd47f9cd6494665e47bf7cf71fccbfce2c0dd
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield loop
    finally:
        loop.close()
        asyncio.set_event_loop(None)


@pytest.mark.asyncio
async def test_agent_run_async(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that the integration creates spans for async agent runs.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()
    items = capture_items("span")

    result = await test_agent.run(
        ["Message demonstrating the absence of truncation.", "Test input"]
    )

    assert result is not None
    assert result.output is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["name"] == "invoke_agent test_agent"
    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.pydantic_ai"

    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_OP] == "gen_ai.invoke_agent"

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    # Check chat span
    chat_span = chat_spans[0]
    assert "chat" in chat_span["name"]
    assert chat_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert json.loads(chat_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]) == [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "text",
                    "text": "Test input",
                },
            ],
        }
    ]
    assert ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS in chat_span["attributes"]
    assert ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS in chat_span["attributes"]


@pytest.mark.asyncio
async def test_agent_run_async_model_error(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    def failing_model(
        messages: "list[ModelMessage]", info: "AgentInfo"
    ) -> ModelResponse:
        raise RuntimeError("model exploded")

    agent = Agent(
        FunctionModel(failing_model),
        name="test_agent",
    )
    items = capture_items("event", "span")

    with pytest.raises(RuntimeError, match="model exploded"):
        await agent.run("Test input")

    (error,) = (item.payload for item in items if item.type == "event")
    assert error["level"] == "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    assert len(spans) == 2

    assert spans[0]["status"] == "error"


def test_agent_run_sync(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
    sync_event_loop: "asyncio.AbstractEventLoop",
) -> None:
    """
    Test that the integration creates spans for sync agent runs.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()
    items = capture_items("span")

    result = test_agent.run_sync(
        ["Message demonstrating the absence of truncation.", "Test input"]
    )

    assert result is not None
    assert result.output is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["name"] == "invoke_agent test_agent"
    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.pydantic_ai"

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1


def test_agent_run_sync_model_error(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    sync_event_loop: "asyncio.AbstractEventLoop",
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    def failing_model(
        messages: "list[ModelMessage]", info: "AgentInfo"
    ) -> ModelResponse:
        raise RuntimeError("model exploded")

    agent = Agent(
        FunctionModel(failing_model),
        name="test_agent",
    )
    items = capture_items("event", "span")

    with pytest.raises(RuntimeError, match="model exploded"):
        agent.run_sync("Test input")

    (error,) = (item.payload for item in items if item.type == "event")
    assert error["level"] == "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    assert len(spans) == 2

    assert spans[0]["status"] == "error"


@pytest.mark.asyncio
async def test_agent_run_stream(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that the integration creates spans for streaming agent runs.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()
    items = capture_items("span")

    async with test_agent.run_stream(
        ["Message demonstrating the absence of truncation.", "Test input"]
    ) as result:
        # Consume the stream
        async for _ in result.stream_output():
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["name"] == "invoke_agent test_agent"
    assert spans[1]["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.pydantic_ai"

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    assert json.loads(
        chat_spans[0]["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
    ) == [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Message demonstrating the absence of truncation.",
                },
                {
                    "type": "text",
                    "text": "Test input",
                },
            ],
        }
    ]
    assert ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS in chat_spans[0]["attributes"]
    # Streaming responses should still have output data
    assert (
        ATTRIBUTE.GEN_AI_RESPONSE_TEXT in chat_spans[0]["attributes"]
        or ATTRIBUTE.GEN_AI_RESPONSE_MODEL in chat_spans[0]["attributes"]
    )


@pytest.mark.asyncio
async def test_agent_run_stream_events(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that run_stream_events creates spans (it uses run internally, so non-streaming).
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Consume all events
    test_agent = get_test_agent()
    items = capture_items("span")

    assert PYDANTIC_AI_VERSION is not None
    if PYDANTIC_AI_VERSION > (2,):
        async with test_agent.run_stream_events(
            ["Message demonstrating the absence of truncation.", "Test input"]
        ) as stream_events:
            async for _ in stream_events:
                pass
    else:
        async for _ in test_agent.run_stream_events(  # type: ignore[attr-defined]
            ["Message demonstrating the absence of truncation.", "Test input"]
        ):
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[-1]["name"] == "invoke_agent test_agent"

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1


@pytest.mark.asyncio
async def test_agent_with_tools(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that tool execution creates execute_tool spans.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def add_numbers(a: int, b: int) -> int:
        """Add two numbers together."""
        return a + b

    items = capture_items("span")

    result = await test_agent.run("What is 5 + 3?")

    assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find child span types (invoke_agent is the transaction, not a child span)
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    tool_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.execute_tool"
    ]

    # Should have tool spans
    assert len(tool_spans) >= 1

    # Check tool span
    tool_span = tool_spans[0]
    assert "execute_tool" in tool_span["name"]
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "execute_tool"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "add_numbers"
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS in tool_span["attributes"]
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT in tool_span["attributes"]

    # Check chat spans have available_tools
    for chat_span in chat_spans:
        assert ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS in chat_span["attributes"]
        available_tools_str = chat_span["attributes"][
            ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS
        ]
        # Available tools is serialized as a string
        assert "add_numbers" in available_tools_str


@pytest.mark.parametrize(
    "handled_tool_call_exceptions",
    [False, True],
)
@pytest.mark.asyncio
async def test_agent_with_tool_model_retry(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
    handled_tool_call_exceptions: bool,
) -> None:
    """
    Test that a handled exception is captured when a tool raises ModelRetry.
    """
    sentry_init(
        integrations=[
            PydanticAIIntegration(
                handled_tool_call_exceptions=handled_tool_call_exceptions
            )
        ],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    retries = 0

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def add_numbers(a: int, b: int) -> float:
        """Add two numbers together, but raises an exception on the first attempt."""
        nonlocal retries
        if retries == 0:
            retries += 1
            raise ModelRetry(message="Try again with the same arguments.")
        return a + b

    items = capture_items("event", "span")

    result = await test_agent.run("What is 5 + 3?")

    assert result is not None

    if handled_tool_call_exceptions:
        (error,) = (item.payload for item in items if item.type == "event")
        assert error["level"] == "error"
        assert error["exception"]["values"][0]["mechanism"]["handled"]

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    # Find child span types (invoke_agent is the transaction, not a child span)
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    tool_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.execute_tool"
    ]

    # Should have tool spans
    assert len(tool_spans) >= 1

    # Check tool spans
    model_retry_tool_span = tool_spans[0]
    assert "execute_tool" in model_retry_tool_span["name"]
    assert (
        model_retry_tool_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME]
        == "execute_tool"
    )
    assert (
        model_retry_tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "add_numbers"
    )
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS in model_retry_tool_span["attributes"]

    tool_span = tool_spans[1]
    assert "execute_tool" in tool_span["name"]
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "execute_tool"
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "add_numbers"
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS in tool_span["attributes"]
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT in tool_span["attributes"]

    # Check chat spans have available_tools
    for chat_span in chat_spans:
        assert ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS in chat_span["attributes"]
        available_tools_str = chat_span["attributes"][
            ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS
        ]

        # Available tools is serialized as a string
        assert "add_numbers" in available_tools_str


@pytest.mark.parametrize(
    "handled_tool_call_exceptions",
    [False, True],
)
@pytest.mark.asyncio
async def test_agent_with_tool_validation_error(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
    handled_tool_call_exceptions: bool,
) -> None:
    """
    Test that a handled exception is captured when a tool has unsatisfiable constraints.
    """
    sentry_init(
        integrations=[
            PydanticAIIntegration(
                handled_tool_call_exceptions=handled_tool_call_exceptions
            )
        ],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def add_numbers(a: Annotated[int, Field(gt=0, lt=0)], b: int) -> int:
        """Add two numbers together."""
        return a + b

    items = capture_items("event", "span")

    result = None
    with pytest.raises(UnexpectedModelBehavior):
        result = await test_agent.run("What is 5 + 3?")

    assert result is None

    if handled_tool_call_exceptions:
        events = [item.payload for item in items if item.type == "event"]
        error = events[0]

        assert error["level"] == "error"
        assert error["exception"]["values"][0]["mechanism"]["handled"]

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    # Check chat spans have available_tools
    assert ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS in chat_spans[0]["attributes"]
    available_tools_str = chat_spans[0]["attributes"][
        ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS
    ]

    # Available tools is serialized as a string
    assert "add_numbers" in available_tools_str


@pytest.mark.asyncio
async def test_agent_with_tools_streaming(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that tool execution works correctly with streaming.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def multiply(a: int, b: int) -> int:
        """Multiply two numbers."""
        return a * b

    items = capture_items("span")

    async with test_agent.run_stream("What is 7 times 8?") as result:
        async for _ in result.stream_output():
            pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    tool_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.execute_tool"
    ]

    # Should have tool spans
    assert len(tool_spans) >= 1

    # Check tool span
    tool_span = tool_spans[0]
    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "multiply"
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS in tool_span["attributes"]
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT in tool_span["attributes"]


@pytest.mark.asyncio
async def test_model_settings(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent_with_settings: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that model settings are captured in spans.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    test_agent_with_settings = get_test_agent_with_settings()
    items = capture_items("span")

    await test_agent_with_settings.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find chat span
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]
    # Check that model settings are captured
    assert chat_span["attributes"].get(ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE) == 0.7
    assert chat_span["attributes"].get(ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS) == 100
    assert chat_span["attributes"].get(ATTRIBUTE.GEN_AI_REQUEST_TOP_P) == 0.9


@pytest.mark.asyncio
async def test_system_prompt_attribute(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that system prompts are included as the first message.
    """
    agent = Agent(
        "test",
        name="test_system",
        system_prompt="You are a helpful assistant specialized in testing.",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    await agent.run("Hello")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # The transaction IS the invoke_agent span, check for messages in chat spans instead
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]

    system_instructions = chat_span["attributes"][ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS]
    assert json.loads(system_instructions) == [
        {
            "type": "text",
            "content": "You are a helpful assistant specialized in testing.",
        }
    ]


@pytest.mark.asyncio
async def test_system_prompt_attribute_no_sensitive_data(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that system prompts are included as the first message.
    """
    agent = Agent(
        "test",
        name="test_system",
        system_prompt="You are a helpful assistant specialized in testing.",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )
    items = capture_items("span")

    await agent.run("Hello")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # The transaction IS the invoke_agent span, check for messages in chat spans instead
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]

    assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in chat_span["attributes"]


@pytest.mark.asyncio
async def test_error_handling(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test error handling in agent execution.
    """
    # Use a simpler test that doesn't cause tool failures
    # as pydantic-ai has complex error handling for tool errors
    agent = Agent(
        "test",
        name="test_error",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    # Simple run that should succeed
    await agent.run("Hello")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["is_segment"] is True
    assert spans[1]["status"] != "error"  # Could be None or some other status


@pytest.mark.asyncio
async def test_no_sensitive_data(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )
    items = capture_items("span")

    test_agent = get_test_agent()
    await test_agent.run("Sensitive input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find child spans (invoke_agent is the transaction, not a child span)
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    # Verify that messages and response text are not captured
    for span in chat_spans:
        assert ATTRIBUTE.GEN_AI_REQUEST_MESSAGES not in span["attributes"]
        assert ATTRIBUTE.GEN_AI_RESPONSE_TEXT not in span["attributes"]


@pytest.mark.asyncio
async def test_tools_no_sensitive_data(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def sensitive_tool(data: str) -> str:
        """A tool with sensitive data."""
        return f"Processed: {data}"

    items = capture_items("span")

    await test_agent.run("Use sensitive tool with private data")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find tool spans
    tool_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.execute_tool"
    ]

    # If tool was executed, verify input/output are not captured
    for tool_span in tool_spans:
        assert ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS not in tool_span["attributes"]
        assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in tool_span["attributes"]


@pytest.mark.asyncio
async def test_multiple_agents_concurrent(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that multiple agents can run concurrently without interfering.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    test_agent = get_test_agent()

    async def run_agent(input_text: str) -> "AgentRunResult[str]":
        return await test_agent.run(input_text)

    items = capture_items("span")

    # Run 3 agents concurrently
    results = await asyncio.gather(*[run_agent(f"Input {i}") for i in range(3)])

    assert len(results) == 3

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    for span in spans:
        if span["is_segment"] is False:
            continue
        assert span["name"] == "invoke_agent test_agent"


@pytest.mark.asyncio
async def test_message_history(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that full conversation history is captured in chat spans.
    """
    agent = Agent(
        "test",
        name="test_history",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Second message with history
    from pydantic_ai import messages

    history: "list[ModelMessage]" = [
        messages.ModelRequest(
            parts=[messages.UserPromptPart(content="Hello, I'm Alice")]
        ),
        messages.ModelResponse(
            parts=[messages.TextPart(content="Hello Alice! How can I help you?")],
            model_name="test",
        ),
    ]
    items = capture_items("span")

    # First message
    await agent.run("Hello, I'm Alice")

    await agent.run("What is my name?", message_history=history)

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    if chat_spans:
        chat_span = chat_spans[0]
        if ATTRIBUTE.GEN_AI_REQUEST_MESSAGES in chat_span["attributes"]:
            messages_data = chat_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
            # Should have multiple messages including history
            assert len(messages_data) > 1


@pytest.mark.asyncio
async def test_gen_ai_system(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that gen_ai.system is set from the model.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    test_agent = get_test_agent()
    items = capture_items("span")

    await test_agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # Find chat span
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]
    # gen_ai.system should be set from the model (TestModel -> 'test')
    assert ATTRIBUTE.GEN_AI_PROVIDER_NAME in chat_span["attributes"]
    assert chat_span["attributes"][ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "test"


@pytest.mark.asyncio
async def test_context_cleanup_after_run(
    sentry_init: "Callable[..., None]", get_test_agent: "Callable[[], Agent[None, str]]"
) -> None:
    """
    Test that the pydantic_ai_agent context is properly cleaned up after agent execution.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Verify context is not set before run
    scope = sentry_sdk.get_current_scope()
    assert "pydantic_ai_agent" not in scope._contexts

    # Run the agent
    test_agent = get_test_agent()
    await test_agent.run("Test input")

    # Verify context is cleaned up after run
    assert "pydantic_ai_agent" not in scope._contexts


def test_context_cleanup_after_run_sync(
    sentry_init: "Callable[..., None]",
    get_test_agent: "Callable[[], Agent[None, str]]",
    sync_event_loop: "asyncio.AbstractEventLoop",
) -> None:
    """
    Test that the pydantic_ai_agent context is properly cleaned up after sync agent execution.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Verify context is not set before run
    scope = sentry_sdk.get_current_scope()
    assert "pydantic_ai_agent" not in scope._contexts

    # Run the agent synchronously
    test_agent = get_test_agent()
    test_agent.run_sync("Test input")

    # Verify context is cleaned up after run
    assert "pydantic_ai_agent" not in scope._contexts


@pytest.mark.asyncio
async def test_context_cleanup_after_streaming(
    sentry_init: "Callable[..., None]", get_test_agent: "Callable[[], Agent[None, str]]"
) -> None:
    """
    Test that the pydantic_ai_agent context is properly cleaned up after streaming execution.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Verify context is not set before run
    scope = sentry_sdk.get_current_scope()
    assert "pydantic_ai_agent" not in scope._contexts

    test_agent = get_test_agent()
    # Run the agent with streaming
    async with test_agent.run_stream("Test input") as result:
        async for _ in result.stream_output():
            pass

    # Verify context is cleaned up after streaming completes
    assert "pydantic_ai_agent" not in scope._contexts


@pytest.mark.asyncio
async def test_context_cleanup_on_error(
    sentry_init: "Callable[..., None]", get_test_agent: "Callable[[], Agent[None, str]]"
) -> None:
    """
    Test that the pydantic_ai_agent context is cleaned up even when an error occurs.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    test_agent = get_test_agent()

    # Create an agent with a tool that raises an error
    @test_agent.tool_plain
    def failing_tool() -> str:
        """A tool that always fails."""
        raise ValueError("Tool error")

    # Verify context is not set before run
    scope = sentry_sdk.get_current_scope()
    assert "pydantic_ai_agent" not in scope._contexts

    # Run the agent - this may or may not raise depending on pydantic-ai's error handling
    try:
        await test_agent.run("Use the failing tool")
    except Exception:
        pass

    # Verify context is cleaned up even if there was an error
    assert "pydantic_ai_agent" not in scope._contexts


@pytest.mark.asyncio
async def test_context_isolation_concurrent_agents(
    sentry_init: "Callable[..., None]", get_test_agent: "Callable[[], Agent[None, str]]"
) -> None:
    """
    Test that concurrent agent executions maintain isolated contexts.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Create a second agent
    agent2 = Agent(
        "test",
        name="test_agent_2",
        system_prompt="Second test agent.",
    )

    async def run_and_check_context(agent: "Agent[None, str]", agent_name: str) -> str:
        """Run an agent and verify its context during and after execution."""
        # Before execution, context should not exist in the outer scope
        outer_scope = sentry_sdk.get_current_scope()

        # Run the agent
        await agent.run(f"Input for {agent_name}")

        # After execution, verify context is cleaned up
        # Note: Due to isolation_scope, we can't easily check the inner scope here,
        # but we can verify the outer scope remains clean
        assert "pydantic_ai_agent" not in outer_scope._contexts

        return agent_name

    test_agent = get_test_agent()
    # Run both agents concurrently
    results = await asyncio.gather(
        run_and_check_context(test_agent, "agent1"),
        run_and_check_context(agent2, "agent2"),
    )

    assert list(results) == ["agent1", "agent2"]

    # Final check: outer scope should be clean
    final_scope = sentry_sdk.get_current_scope()
    assert "pydantic_ai_agent" not in final_scope._contexts


# ==================== Additional Coverage Tests ====================


@pytest.mark.asyncio
async def test_invoke_agent_with_list_user_prompt(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that invoke_agent span handles list user prompts correctly.
    """
    agent = Agent(
        "test",
        name="test_list_prompt",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    # Use a list as user prompt
    await agent.run(["First part", "Second part"])

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    if ATTRIBUTE.GEN_AI_REQUEST_MESSAGES in spans[0]["attributes"]:
        messages_str = spans[0]["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
        assert "First part" in messages_str
        assert "Second part" in messages_str


@pytest.mark.asyncio
async def test_invoke_agent_with_instructions(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that invoke_agent span handles instructions correctly.
    """
    from pydantic_ai import Agent

    agent = Agent(
        "test",
        name="test_instructions",
        instructions=["Instruction 1", "Instruction 2"],
        system_prompt="System prompt",
    )

    # pydantic-ai >=2.36.0 joins multiple instructions with a blank line, earlier versions with a single newline
    assert PYDANTIC_AI_VERSION is not None
    instructions_separator = "\n\n" if PYDANTIC_AI_VERSION >= (2, 36) else "\n"

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    await agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # The transaction IS the invoke_agent span, check for messages in chat spans instead
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]

    system_instructions = chat_span["attributes"][ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS]
    assert json.loads(system_instructions) == [
        {"type": "text", "content": "System prompt"},
        {
            "type": "text",
            "content": f"Instruction 1{instructions_separator}Instruction 2",
        },
    ]


@pytest.mark.asyncio
async def test_invoke_agent_with_instructions_no_sensitive_data(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that invoke_agent span handles instructions correctly.
    """
    from pydantic_ai import Agent

    agent = Agent(
        "test",
        name="test_instructions",
        instructions=["Instruction 1", "Instruction 2"],
        system_prompt="System prompt",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )
    items = capture_items("span")

    await agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    # The transaction IS the invoke_agent span, check for messages in chat spans instead
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]

    assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in chat_span["attributes"]


@pytest.mark.asyncio
async def test_model_name_extraction_with_callable(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test model name extraction when model has a callable name() method.
    """
    from unittest.mock import MagicMock

    from sentry_sdk.integrations.pydantic_ai.utils import _get_model_name

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Test the utility function directly
    mock_model = MagicMock()
    # Remove model_name attribute so it checks name() next
    del mock_model.model_name
    mock_model.name = lambda: "custom-model-name"

    # Get model name - should call the callable name()
    result = _get_model_name(mock_model)

    # Should return the result from callable
    assert result == "custom-model-name"


@pytest.mark.asyncio
async def test_model_name_extraction_fallback_to_str(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test model name extraction falls back to str() when no name attribute exists.
    """
    from unittest.mock import MagicMock

    from sentry_sdk.integrations.pydantic_ai.utils import _get_model_name

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Test the utility function directly
    mock_model = MagicMock()
    # Remove name and model_name attributes
    del mock_model.name
    del mock_model.model_name

    # Get model name - should fall back to str()
    result = _get_model_name(mock_model)

    # Should return string representation
    assert result is not None
    assert isinstance(result, str)


@pytest.mark.asyncio
async def test_usage_data_partial(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that usage data is correctly handled when only some fields are present.
    """
    agent = Agent(
        "test",
        name="test_usage",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    await agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    assert len(chat_spans) == 1

    # Check that usage data fields exist (they may or may not be set depending on TestModel)
    chat_span = chat_spans[0]
    # At minimum, the span should have been created
    assert chat_span is not None


@pytest.mark.asyncio
async def test_agent_data_from_scope(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that agent data can be retrieved from Sentry scope when not passed directly.
    """

    agent = Agent(
        "test",
        name="test_scope_agent",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    # The integration automatically sets agent in scope during execution
    await agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[1]["name"] == "invoke_agent test_scope_agent"


@pytest.mark.asyncio
async def test_available_tools_without_description(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that available tools are captured even when description is missing.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def tool_without_desc(x: int) -> int:
        # No docstring = no description
        return x * 2

    items = capture_items("span")

    await test_agent.run("Use the tool with 5")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    if chat_spans:
        chat_span = chat_spans[0]
        if ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS in chat_span["attributes"]:
            tools_str = chat_span["attributes"][
                ATTRIBUTE.GEN_AI_REQUEST_AVAILABLE_TOOLS
            ]
            assert "tool_without_desc" in tools_str


@pytest.mark.asyncio
async def test_output_with_tool_calls(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    Test that tool calls in model response are captured correctly.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def calc_tool(value: int) -> int:
        """Calculate something."""
        return value + 10

    items = capture_items("span")

    await test_agent.run("Use calc_tool with 5")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    # At least one chat span should exist
    assert len(chat_spans) >= 1

    # Check if tool calls are captured in response
    # Tool calls may or may not be in response depending on TestModel behavior
    # Just verify the span was created and has basic data
    assert ATTRIBUTE.GEN_AI_OPERATION_NAME in chat_spans[0]["attributes"]


@pytest.mark.asyncio
async def test_message_formatting_with_different_parts(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that different message part types are handled correctly in ai_client span.
    """
    from pydantic_ai import Agent, messages

    agent = Agent(
        "test",
        name="test_message_parts",
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create message history with different part types
    history: "list[ModelMessage]" = [
        messages.ModelRequest(parts=[messages.UserPromptPart(content="Hello")]),
        messages.ModelResponse(
            parts=[
                messages.TextPart(content="Hi there!"),
            ],
            model_name="test",
        ),
    ]
    items = capture_items("span")

    await agent.run("What did I say?", message_history=history)

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    # Should have chat spans
    assert len(chat_spans) == 1

    # Check that messages are captured
    chat_span = chat_spans[0]
    if ATTRIBUTE.GEN_AI_REQUEST_MESSAGES in chat_span["attributes"]:
        messages_data = chat_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
        assert messages_data is not None


@pytest.mark.asyncio
async def test_update_invoke_agent_span_with_none_output(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that update_invoke_agent_span handles None output gracefully.
    """
    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.invoke_agent import (
        update_invoke_agent_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Update with None output - should not raise
    update_invoke_agent_span(span, None)

    span.end()


@pytest.mark.asyncio
async def test_update_ai_client_span_with_none_response(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that update_ai_client_span handles None response gracefully.
    """
    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import (
        update_ai_client_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Update with None response - should not raise
    update_ai_client_span(span, None)

    span.end()


@pytest.mark.asyncio
async def test_agent_without_name(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that agent without a name is handled correctly.
    """
    # Create agent without explicit name
    agent = Agent("test")

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    await agent.run("Test input")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert "invoke_agent" in spans[1]["name"]


@pytest.mark.asyncio
async def test_input_messages_error_handling(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_input_messages handles errors gracefully.
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Pass invalid messages that would cause an error
    invalid_messages = [object()]  # Plain object without expected attributes

    # Should not raise, error is caught internally
    _set_input_messages(span, invalid_messages)  # type: ignore[arg-type]

    span.end()


@pytest.mark.asyncio
async def test_available_tools_error_handling(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_available_tools handles errors gracefully.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.utils import _set_available_tools

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create mock agent with invalid toolset
    mock_agent = MagicMock()
    mock_agent._function_toolset.tools.items.side_effect = Exception("Error")

    # Should not raise, error is caught internally
    _set_available_tools(span, mock_agent)

    span.end()


@pytest.mark.asyncio
async def test_set_usage_data_with_none_usage(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_usage_data handles None usage gracefully.
    """
    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import _set_usage_data

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Pass None usage - should not raise
    _set_usage_data(span, None)  # type: ignore[arg-type]

    span.end()


@pytest.mark.asyncio
async def test_set_usage_data_with_partial_fields(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_usage_data handles usage with only some fields.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import _set_usage_data

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create usage object with only some fields
    mock_usage = MagicMock()
    mock_usage.input_tokens = 100
    mock_usage.output_tokens = None  # Missing
    mock_usage.total_tokens = 100

    # Should only set the non-None fields
    _set_usage_data(span, mock_usage)

    span.end()


@pytest.mark.asyncio
async def test_message_parts_with_tool_return(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that ToolReturnPart messages are handled correctly.
    """
    from pydantic_ai import Agent

    agent = Agent(
        "test",
        name="test_tool_return",
    )

    @agent.tool_plain
    def test_tool(x: int) -> int:
        """Test tool."""
        return x * 2

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    # Run with history containing tool return
    await agent.run("Use test_tool with 5")

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]

    # Should have chat spans
    assert len(chat_spans) == 2


@pytest.mark.asyncio
async def test_message_parts_with_list_content(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that message parts with list content are handled correctly.
    """
    from unittest.mock import MagicMock

    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create message with list content
    mock_msg = MagicMock()
    mock_part = MagicMock()
    mock_part.content = ["item1", "item2", {"complex": "item"}]
    mock_msg.parts = [mock_part]
    mock_msg.instructions = None

    # Should handle list content
    _set_input_messages(span, [mock_msg])

    span.end()


@pytest.mark.asyncio
async def test_output_data_transformations(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test transformation of the model response from `Hooks.on.after_model_request`.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    def response_model(
        messages: "list[ModelMessage]", info: "AgentInfo"
    ) -> ModelResponse:
        if isinstance(messages[-1].parts[-1], ToolReturnPart):
            return ModelResponse(
                parts=[
                    ThinkingPart(content="5 times 3 is 15."),
                    TextPart(content="The answer is 15."),
                ]
            )

        return ModelResponse(
            parts=[ToolCallPart(tool_name="multiply", args={"a": 5, "b": 3})]
        )

    agent = Agent(FunctionModel(response_model), name="test_agent")

    @agent.tool_plain
    def multiply(a: int, b: int) -> int:
        """Multiply two numbers."""
        return a * b

    items = capture_items("span")

    await agent.run("What is 5 times 3?")
    sentry_sdk.flush()

    spans = [item.payload for item in items]

    invoke_agent_span = next(
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == "gen_ai.invoke_agent"
    )
    assert invoke_agent_span["attributes"][ATTRIBUTE.GEN_AI_RESPONSE_TEXT] == (
        "The answer is 15."
    )

    chat_spans = [
        span
        for span in spans
        if span["attributes"].get(ATTRIBUTE.SENTRY_OP) == "gen_ai.chat"
    ]
    assert json.loads(
        chat_spans[0]["attributes"][ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES]
    ) == [
        {
            "role": "assistant",
            "parts": [
                {
                    "type": "tool_call",
                    "name": "multiply",
                    "arguments": '{"a": 5, "b": 3}',
                }
            ],
        }
    ]
    assert json.loads(
        chat_spans[1]["attributes"][ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES]
    ) == [
        {
            "role": "assistant",
            "parts": [
                {"type": "reasoning", "content": "5 times 3 is 15."},
                {"type": "text", "content": "The answer is 15."},
            ],
        }
    ]


@pytest.mark.asyncio
async def test_output_data_error_handling(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_output_data handles errors in formatting gracefully.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import _set_output_data

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create mock response that will cause error
    mock_response = MagicMock()
    mock_response.model_name = "test-model"
    mock_response.parts = [MagicMock(side_effect=Exception("Error"))]

    # Should catch error and not crash
    _set_output_data(span, mock_response)

    span.end()


@pytest.mark.asyncio
async def test_message_with_system_prompt_part(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that SystemPromptPart is handled with correct role.
    """
    from unittest.mock import MagicMock

    from pydantic_ai import messages

    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create message with SystemPromptPart
    system_part = messages.SystemPromptPart(content="You are a helpful assistant")

    mock_msg = MagicMock()
    mock_msg.parts = [system_part]
    mock_msg.instructions = None

    # Should handle system prompt
    _set_input_messages(span, [mock_msg])

    span.end()


@pytest.mark.asyncio
async def test_message_with_instructions(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that messages with instructions field are handled correctly.
    """
    from unittest.mock import MagicMock

    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create message with instructions
    mock_msg = MagicMock()
    mock_msg.instructions = "System instructions here"
    mock_part = MagicMock()
    mock_part.content = "User message"
    mock_msg.parts = [mock_part]

    # Should extract system prompt from instructions
    _set_input_messages(span, [mock_msg])

    span.end()


@pytest.mark.asyncio
async def test_set_input_messages_without_prompts(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_input_messages respects _should_send_prompts().
    """
    import sentry_sdk

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    span = sentry_sdk.start_span(name="test_span")

    # Even with messages, should not set them
    messages = ["test"]
    _set_input_messages(span, messages)  # type: ignore[arg-type]

    span.end()


@pytest.mark.asyncio
async def test_get_model_name_with_exception_in_callable(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _get_model_name handles exceptions in name() callable.
    """
    from unittest.mock import MagicMock

    from sentry_sdk.integrations.pydantic_ai.utils import _get_model_name

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Create model with callable name that raises exception
    mock_model = MagicMock()
    mock_model.name = MagicMock(side_effect=Exception("Error"))

    # Should fall back to str()
    result = _get_model_name(mock_model)

    # Should return something (str fallback)
    assert result is not None


@pytest.mark.asyncio
async def test_get_model_name_with_string_model(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _get_model_name handles string models.
    """
    from sentry_sdk.integrations.pydantic_ai.utils import _get_model_name

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Pass a string as model
    result = _get_model_name("gpt-4")

    # Should return the string
    assert result == "gpt-4"


@pytest.mark.asyncio
async def test_get_model_name_with_none(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _get_model_name handles None model.
    """
    from sentry_sdk.integrations.pydantic_ai.utils import _get_model_name

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Pass None
    result = _get_model_name(None)

    # Should return None
    assert result is None


@pytest.mark.asyncio
async def test_set_available_tools_without_toolset(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_available_tools handles agent without toolset.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.utils import _set_available_tools

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create agent without _function_toolset
    mock_agent = MagicMock()
    del mock_agent._function_toolset

    # Should handle gracefully
    _set_available_tools(span, mock_agent)

    span.end()


@pytest.mark.asyncio
async def test_set_available_tools_with_schema(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that _set_available_tools extracts tool schema correctly.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.utils import _set_available_tools

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    span = sentry_sdk.start_span(name="test_span")

    # Create agent with toolset containing schema
    mock_agent = MagicMock()
    mock_tool = MagicMock()
    mock_schema = MagicMock()
    mock_schema.description = "Test tool description"
    mock_schema.json_schema = {"type": "object", "properties": {}}
    mock_tool.function_schema = mock_schema

    mock_agent._function_toolset.tools = {"test_tool": mock_tool}

    # Should extract schema
    _set_available_tools(span, mock_agent)

    span.end()


@pytest.mark.asyncio
async def test_execute_tool_span_creation(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test direct creation of execute_tool span.
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import (
        execute_tool_span,
        update_execute_tool_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create execute_tool span
    with execute_tool_span("test_tool", {"arg": "value"}, None, "function") as span:
        # Update with result
        update_execute_tool_span(span, {"result": "success"})


@pytest.mark.asyncio
async def test_execute_tool_span_with_mcp_type(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test execute_tool span with MCP tool type.
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import (
        execute_tool_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create execute_tool span with mcp type
    with execute_tool_span("mcp_tool", {"arg": "value"}, None, "mcp") as span:
        # Verify type is set
        assert span is not None


@pytest.mark.asyncio
async def test_execute_tool_span_without_prompts(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that execute_tool span respects _should_send_prompts().
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import (
        execute_tool_span,
        update_execute_tool_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create execute_tool span
    with execute_tool_span("test_tool", {"arg": "value"}, None, "function") as span:
        # Update with result - should not set input/output
        update_execute_tool_span(span, {"result": "success"})


@pytest.mark.asyncio
async def test_execute_tool_span_with_none_args(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test execute_tool span with None args.
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import execute_tool_span

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create execute_tool span with None args
    with execute_tool_span("test_tool", None, None, "function") as span:  # type: ignore[arg-type]
        assert span is not None


@pytest.mark.asyncio
async def test_update_execute_tool_span_with_none_span(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that update_execute_tool_span handles None span gracefully.
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import (
        update_execute_tool_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Update with None span - should not raise
    update_execute_tool_span(None, {"result": "success"})  # type: ignore[arg-type]

    # Should not crash
    assert True


@pytest.mark.asyncio
async def test_update_execute_tool_span_with_none_result(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that update_execute_tool_span handles None result gracefully.
    """
    from sentry_sdk.integrations.pydantic_ai.spans.execute_tool import (
        execute_tool_span,
        update_execute_tool_span,
    )

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create execute_tool span
    with execute_tool_span("test_tool", {"arg": "value"}, None, "function") as span:
        # Update with None result
        update_execute_tool_span(span, None)


@pytest.mark.asyncio
async def test_tool_execution_without_span_context(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that tool execution patch handles case when no span context exists.
    This tests the code path where current_span is None in _patch_tool_execution.
    """
    # Import the patching function

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Create a simple agent with no tools (won't have function_toolset)
    agent = Agent("test", name="test_no_span")

    # Call without span context (no transaction active)
    # The patches should handle this gracefully
    result = await agent.run("test")
    assert result.output is not None


@pytest.mark.asyncio
async def test_invoke_agent_span_with_callable_instruction(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that invoke_agent_span skips callable instructions correctly.
    """
    from unittest.mock import MagicMock

    from sentry_sdk.integrations.pydantic_ai.spans.invoke_agent import invoke_agent_span

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create mock agent with callable instruction
    mock_agent = MagicMock()
    mock_agent.name = "test_agent"
    mock_agent._system_prompts = []

    # Add both string and callable instructions
    mock_callable = lambda: "Dynamic instruction"
    mock_agent._instructions = ["Static instruction", mock_callable]

    # Create span
    span = invoke_agent_span("Test prompt", mock_agent, None)
    span.end()


@pytest.mark.asyncio
async def test_invoke_agent_span_with_string_instructions(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that invoke_agent_span handles string instructions (not list).
    """
    from unittest.mock import MagicMock

    from sentry_sdk.integrations.pydantic_ai.spans.invoke_agent import invoke_agent_span

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    # Create mock agent with string instruction
    mock_agent = MagicMock()
    mock_agent.name = "test_agent"
    mock_agent._system_prompts = []
    mock_agent._instructions = "Single instruction string"

    # Create span
    span = invoke_agent_span("Test prompt", mock_agent, None)
    span.end()


@pytest.mark.asyncio
async def test_ai_client_span_with_streaming_flag(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that ai_client_span reads streaming flag from scope.
    """
    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import ai_client_context

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Set streaming flag in scope
    scope = sentry_sdk.get_current_scope()
    scope._contexts["pydantic_ai_agent"] = {"_streaming": True}

    # Create ai_client span
    span = ai_client_context([], None, None, None).span  # type: ignore[arg-type]
    span.end()


@pytest.mark.asyncio
async def test_ai_client_span_gets_agent_from_scope(
    sentry_init: "Callable[..., None]",
) -> None:
    """
    Test that ai_client_span gets agent from scope when not passed.
    """
    from unittest.mock import MagicMock

    import sentry_sdk
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import ai_client_context

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )

    # Set agent in scope
    scope = sentry_sdk.get_current_scope()
    mock_agent = MagicMock()
    mock_agent.name = "test_agent"
    mock_agent._function_toolset = MagicMock()
    mock_agent._function_toolset.tools = {}
    scope._contexts["pydantic_ai_agent"] = {"_agent": mock_agent}

    # Create ai_client span without passing agent
    span = ai_client_context([], None, None, None).span  # type: ignore[arg-type]
    span.end()


def _get_messages_from_span(span_data: "dict[str, Any]") -> "Any":
    """Helper to extract and parse messages from span data."""
    messages_data = span_data[ATTRIBUTE.GEN_AI_REQUEST_MESSAGES]
    return (
        json.loads(messages_data) if isinstance(messages_data, str) else messages_data
    )


def _find_binary_content(
    messages_data: "list[dict[str, Any]]",
    expected_modality: str,
    expected_mime_type: str,
) -> bool:
    """Helper to find and verify binary content in messages."""
    for msg in messages_data:
        if "content" not in msg:
            continue
        for content_item in msg["content"]:
            if content_item.get("type") == "blob":
                assert content_item["modality"] == expected_modality
                assert content_item["mime_type"] == expected_mime_type
                assert content_item["content"] == BLOB_DATA_SUBSTITUTE
                return True
    return False


@pytest.mark.asyncio
async def test_binary_content_encoding_image(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """Test that BinaryContent with image data is properly encoded in messages."""
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    span = sentry_sdk.start_span(
        name="custom span", attributes={ATTRIBUTE.SENTRY_OP: "test_span"}
    )
    binary_content = BinaryContent(
        data=b"fake_image_data_12345", media_type="image/png"
    )
    user_part = UserPromptPart(content=["Look at this image:", binary_content])
    mock_msg = MagicMock()
    mock_msg.parts = [user_part]
    mock_msg.instructions = None

    _set_input_messages(span, [mock_msg])
    span.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    span_data = spans[0]["attributes"]
    messages_data = _get_messages_from_span(span_data)
    assert _find_binary_content(messages_data, "image", "image/png")


@pytest.mark.asyncio
async def test_binary_content_encoding_mixed_content(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """Test that BinaryContent mixed with text content is properly handled."""
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    span = sentry_sdk.start_span(
        name="custom span", attributes={ATTRIBUTE.SENTRY_OP: "test_span"}
    )
    binary_content = BinaryContent(data=b"fake_image_bytes", media_type="image/jpeg")
    user_part = UserPromptPart(
        content=["Here is an image:", binary_content, "What do you see?"]
    )
    mock_msg = MagicMock()
    mock_msg.parts = [user_part]
    mock_msg.instructions = None

    _set_input_messages(span, [mock_msg])
    span.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    span_data = spans[0]["attributes"]
    messages_data = _get_messages_from_span(span_data)

    # Verify both text and binary content are present
    found_text = any(
        content_item.get("type") == "text"
        for msg in messages_data
        if "content" in msg
        for content_item in msg["content"]
    )
    assert found_text, "Text content should be found"
    assert _find_binary_content(messages_data, "image", "image/jpeg")


@pytest.mark.asyncio
async def test_binary_content_in_agent_run(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """Test that BinaryContent in actual agent run is properly captured in spans."""
    agent = Agent("test", name="test_binary_agent")

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    binary_content = BinaryContent(
        data=b"fake_image_data_for_testing", media_type="image/png"
    )
    items = capture_items("span")

    await agent.run(["Analyze this image:", binary_content])

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1

    chat_span = chat_spans[0]
    if ATTRIBUTE.GEN_AI_REQUEST_MESSAGES in chat_span["attributes"]:
        messages_str = str(chat_span["attributes"][ATTRIBUTE.GEN_AI_REQUEST_MESSAGES])

        assert any(keyword in messages_str for keyword in ["blob", "image", "base64"])


@pytest.mark.asyncio
async def test_set_usage_data_with_cache_tokens(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """Test that cache_read_tokens and cache_write_tokens are tracked."""
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    span = sentry_sdk.start_span(
        name="custom span", attributes={ATTRIBUTE.SENTRY_OP: "test_span"}
    )
    usage = RequestUsage(
        input_tokens=100,
        output_tokens=50,
        cache_read_tokens=80,
        cache_write_tokens=20,
    )
    _set_usage_data(span, usage)
    span.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    assert spans[0]["attributes"][ATTRIBUTE.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS] == 80
    assert (
        spans[0]["attributes"][ATTRIBUTE.GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS] == 20
    )


@pytest.mark.parametrize(
    "url,image_url_kwargs,expected_content",
    [
        pytest.param(
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {},
            BLOB_DATA_SUBSTITUTE,
            id="base64_data_url",
        ),
        pytest.param(
            "https://example.com/image.png",
            {},
            "https://example.com/image.png",
            id="http_url_no_redaction",
        ),
        pytest.param(
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {"media_type": "image/png"},
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            id="http_url_with_base64_query_param",
        ),
        pytest.param(
            "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciLz4=",
            {},
            BLOB_DATA_SUBSTITUTE,
            id="complex_mime_type",
        ),
        pytest.param(
            "data:image/png;name=file.png;base64,iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {},
            BLOB_DATA_SUBSTITUTE,
            id="optional_parameters",
        ),
        pytest.param(
            "data:text/plain;charset=utf-8;name=hello.txt;base64,SGVsbG8sIFdvcmxkIQ==",
            {},
            BLOB_DATA_SUBSTITUTE,
            id="multiple_optional_parameters",
        ),
    ],
)
def test_image_url_base64_content_in_span(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    url: str,
    image_url_kwargs: "dict[str, Any]",
    expected_content: str,
) -> None:
    from sentry_sdk.integrations.pydantic_ai.spans.ai_client import ai_client_context

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    found_image = False
    items = capture_items("span")

    image_url = ImageUrl(url=url, **image_url_kwargs)
    user_part = UserPromptPart(content=["Look at this image:", image_url])
    mock_msg = MagicMock()
    mock_msg.parts = [user_part]
    mock_msg.instructions = None

    span = ai_client_context([mock_msg], None, None, None).span  # type: ignore[arg-type]
    span.end()

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    assert len(chat_spans) == 1
    messages_data = _get_messages_from_span(chat_spans[0]["attributes"])

    for msg in messages_data:
        if "content" not in msg:
            continue
        for content_item in msg["content"]:
            if content_item.get("type") == "image":
                found_image = True
                assert content_item["content"] == expected_content

    assert found_image, "Image content item should be found in messages data"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url, image_url_kwargs, expected_content",
    [
        pytest.param(
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {},
            BLOB_DATA_SUBSTITUTE,
            id="base64_data_url_redacted",
        ),
        pytest.param(
            "https://example.com/image.png",
            {},
            "https://example.com/image.png",
            id="http_url_no_redaction",
        ),
        pytest.param(
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {},
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            id="http_url_with_base64_query_param",
        ),
        pytest.param(
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            {"media_type": "image/png"},
            "https://example.com/api?data=iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs",
            id="http_url_with_base64_query_param_and_media_type",
        ),
    ],
)
async def test_invoke_agent_image_url(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    url: str,
    image_url_kwargs: "dict[str, Any]",
    expected_content: str,
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    agent = Agent("test", name="test_image_url_agent")

    image_url = ImageUrl(url=url, **image_url_kwargs)
    items = capture_items("span")

    await agent.run([image_url, "Describe this image"])

    found_image = False

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    chat_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.chat"
    ]
    messages_data = _get_messages_from_span(chat_spans[0]["attributes"])
    for msg in messages_data:
        if "content" not in msg:
            continue
        for content_item in msg["content"]:
            if content_item.get("type") == "image":
                assert content_item["content"] == expected_content
                found_image = True

    assert found_image, "Image content item should be found in messages data"


@pytest.mark.asyncio
async def test_tool_description_in_execute_tool_span(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
) -> None:
    """
    Test that tool description from the tool's docstring is included in execute_tool spans.
    """
    agent = Agent(
        "test",
        name="test_agent",
        system_prompt="You are a helpful test assistant.",
    )

    @agent.tool_plain
    def multiply_numbers(a: int, b: int) -> int:
        """Multiply two numbers and return the product."""
        return a * b

    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )
    items = capture_items("span")

    result = await agent.run("What is 5 times 3?")
    assert result is not None

    sentry_sdk.flush()
    spans = [item.payload for item in items]

    tool_spans = [
        s
        for s in spans
        if s["attributes"].get(ATTRIBUTE.SENTRY_OP, "") == "gen_ai.execute_tool"
    ]

    assert len(tool_spans) >= 1

    tool_span = tool_spans[0]

    assert tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_NAME] == "multiply_numbers"
    assert ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION in tool_span["attributes"]
    assert (
        "Multiply two numbers"
        in tool_span["attributes"][ATTRIBUTE.GEN_AI_TOOL_DESCRIPTION]
    )


def _spans_by_op(items: "list[UnwrappedItem]") -> "list[tuple[str, dict[str, Any]]]":
    """Normalize captured spans to a list of (op, data) tuples.

    Works for both the span-streaming/gen-AI-span-streaming payloads and the
    classic transaction payload so data collection assertions can be shared.
    """
    sentry_sdk.flush()
    return [
        (
            item.payload["attributes"].get(ATTRIBUTE.SENTRY_OP, ""),
            item.payload["attributes"],
        )
        for item in items
        if item.type == "span"
    ]


@pytest.mark.parametrize(
    "gen_ai,expect_outputs",
    [
        pytest.param(
            {"inputs": True, "outputs": False},
            False,
            id="gen-ai-outputs-disabled-drops-text-and-tool-calls",
        ),
        pytest.param(
            {"inputs": False, "outputs": True},
            True,
            id="gen-ai-inputs-disabled-does-not-affect-output-messages",
        ),
    ],
)
@pytest.mark.asyncio
async def test_data_collection_gen_ai_output_message_parts_follow_outputs_gate(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
    gen_ai: "dict[str, bool]",
    expect_outputs: bool,
) -> None:
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={"gen_ai": gen_ai},
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def add_numbers(a: int, b: int) -> int:
        return a + b

    items = capture_items("transaction", "span")

    result = await test_agent.run("What is 5 + 3?")
    assert result is not None

    spans = _spans_by_op(items)
    chat_spans = [data for op, data in spans if op == "gen_ai.chat"]

    # The test model calls the tool on the first response and answers with text
    # on the second, so a single run produces both part types.
    assert len(chat_spans) >= 2

    parts = []
    for chat_span in chat_spans:
        for message in json.loads(
            chat_span.get(ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES, "[]")
        ):
            parts.extend(message["parts"])

    part_types = {part["type"] for part in parts}

    if expect_outputs:
        assert "text" in part_types

        tool_calls = [part for part in parts if part["type"] == "tool_call"]
        assert len(tool_calls) >= 1
        assert tool_calls[0]["name"] == "add_numbers"
        assert tool_calls[0]["arguments"]
    else:
        assert part_types == set()

    for chat_span in chat_spans:
        assert ATTRIBUTE.GEN_AI_RESPONSE_MODEL in chat_span

        if not expect_outputs:
            assert ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES not in chat_span


@pytest.mark.asyncio
async def test_data_collection_gen_ai_request_messages_keep_tool_returns_when_outputs_disabled(
    sentry_init: "Callable[..., None]",
    capture_items: "Callable[..., list[UnwrappedItem]]",
    get_test_agent: "Callable[[], Agent[None, str]]",
) -> None:
    """
    A tool return value is an output on the `gen_ai.execute_tool` span, so
    `outputs: False` drops it there. The same value is then fed back into the
    next model call, where it is an input, so `inputs: True` records it under
    `gen_ai.request.messages`. This is intended: the gates describe a value's
    position in the call being instrumented, not which party produced it.
    """
    sentry_init(
        integrations=[PydanticAIIntegration()],
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": True, "outputs": False}},
    )

    test_agent = get_test_agent()

    @test_agent.tool_plain
    def add_numbers(a: int, b: int) -> int:
        return a + b

    items = capture_items("transaction", "span")

    result = await test_agent.run("What is 5 + 3?")
    assert result is not None

    spans = _spans_by_op(items)
    chat_spans = [data for op, data in spans if op == "gen_ai.chat"]
    tool_spans = [data for op, data in spans if op == "gen_ai.execute_tool"]

    assert len(chat_spans) >= 2
    assert len(tool_spans) >= 1

    # Derive the expected return value from the arguments the model actually
    # sent, so the assertion does not depend on the test model's defaults.
    tool_span = tool_spans[0]
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in tool_span
    tool_input = json.loads(tool_span[ATTRIBUTE.GEN_AI_TOOL_CALL_ARGUMENTS])
    expected_tool_return = str(tool_input["a"] + tool_input["b"])

    tool_messages = [
        message
        for chat_span in chat_spans
        for message in json.loads(
            chat_span.get(ATTRIBUTE.GEN_AI_REQUEST_MESSAGES, "[]")
        )
        if message["role"] == "tool"
    ]

    assert len(tool_messages) >= 1
    assert tool_messages[0]["tool_call_id"] == "add_numbers"
    assert tool_messages[0]["content"] == [
        {"type": "text", "text": expected_tool_return}
    ]
