"""
Unit tests for the MCP (Model Context Protocol) integration.

This test suite covers:
- Tool handlers (sync and async)
- Prompt handlers (sync and async)
- Resource handlers (sync and async)
- Error handling for each handler type
- Request context data extraction (request_id, session_id, transport)
- Tool result content extraction (various formats)
- Span data validation
- Origin tracking

The tests drive real MCP servers over the stdio, StreamableHTTP, and SSE
transports to verify that the integration properly instruments MCP handlers
with Sentry spans.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest import mock

import anyio
import pytest
from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk.utils import package_version

try:
    from unittest.mock import AsyncMock
except ImportError:

    class AsyncMock(mock.MagicMock):  # type: ignore[no-redef]
        async def __call__(self, *args, **kwargs):
            return super(AsyncMock, self).__call__(*args, **kwargs)


from mcp.server.lowlevel import Server

MCP_PACKAGE_VERSION = package_version("mcp")

try:
    from mcp.server.lowlevel.server import (  # type: ignore[attr-defined]
        request_ctx,
    )
except ImportError:
    request_ctx = None

from mcp.server.sse import SseServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp_types import (
    CallToolRequestParams,
    CallToolResult,
    GetPromptRequestParams,
    GetPromptResult,
    PromptMessage,
    ReadResourceRequestParams,
    ReadResourceResult,
    TextContent,
    TextResourceContents,
)
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.mcp import MCPIntegration, _sentry_middleware


def _get_response(session_message):
    """Extract the JSON-RPC response from a SessionMessage (v1 or v2)."""
    msg = session_message.message
    if hasattr(msg, "root"):
        return msg.root
    return msg


def _find_mcp_span(items, method_name=None):
    """Return the first captured MCP span item payload matching method_name."""
    for item in items:
        if item.type != "span":
            continue
        attrs = item.payload.get("attributes", {})
        if attrs.get(ATTRIBUTE.SENTRY_OP) != OP.MCP_SERVER:
            continue
        if (
            method_name is not None
            and attrs.get(ATTRIBUTE.MCP_METHOD_NAME) != method_name
        ):
            continue
        return item.payload
    return None


def _streamable_http_app(server, *, stateless=False):
    """Mount a server on the StreamableHTTP transport, stateful or stateless."""
    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
        stateless=stateless,
    )
    return Starlette(
        routes=[Mount("/mcp", app=session_manager.handle_request)],
        lifespan=lambda app: session_manager.run(),
    )


@pytest.fixture(autouse=True)
def reset_request_ctx():
    """Reset request context before and after each test"""
    if request_ctx is not None:
        try:
            if request_ctx.get() is not None:
                request_ctx.set(None)
        except LookupError:
            pass

    yield

    if request_ctx is not None:
        try:
            request_ctx.set(None)
        except LookupError:
            pass


class MockTextContent:
    """Mock TextContent object"""

    def __init__(self, text):
        self.text = text


@pytest.mark.asyncio
async def test_tool_handler_constructor_registration(sentry_init, capture_items, stdio):
    """v2 handlers registered via the Server(...) constructor are instrumented.

    This is the dominant v2 registration path (used by lowlevel examples and by
    the in-tree MCPServer), distinct from add_request_handler.
    """
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    async def test_tool(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"result": "success"}),
                )
            ],
            structured_content={"result": "success"},
        )

    server = Server("test-server", on_call_tool=test_tool)
    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={"name": "calculate", "arguments": {"x": 10}},
        request_id="req-ctor",
    )
    sentry_sdk.flush()
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "calculate"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-ctor"


@pytest.mark.asyncio
async def test_mcpserver_high_level_tool_instrumented(
    sentry_init, capture_items, stdio
):
    """The in-tree high-level MCPServer wires its handlers through the lowlevel
    Server(...) constructor, so its tool calls are instrumented too."""
    from mcp.server import MCPServer

    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    mcp_server = MCPServer("test-server")

    @mcp_server.tool()
    def add(a: int, b: int) -> int:
        return a + b

    items = capture_items("span")
    await stdio(
        mcp_server._lowlevel_server,
        method="tools/call",
        params={"name": "add", "arguments": {"a": 2, "b": 3}},
        request_id="req-mcpserver",
    )

    sentry_sdk.flush()
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert span["name"] == "tools/call add"
    assert span["attributes"][ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"


@pytest.mark.asyncio
async def test_wrapping_handler_is_idempotent(sentry_init, capture_items, stdio):
    """Re-registering an already-wrapped handler via add_request_handler must
    not double-wrap — invoking it should produce exactly one MCP span."""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    async def test_tool(ctx, params):
        return CallToolResult(
            content=[TextContent(type="text", text="ok")],
            structured_content={"result": "ok"},
        )

    server = Server("test-server", on_call_tool=test_tool)
    entry = server.get_request_handler("tools/call")
    server.add_request_handler("tools/call", CallToolRequestParams, entry.handler)
    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={"name": "add", "arguments": {}},
        request_id="req-idempotent",
    )
    sentry_sdk.flush()
    mcp_spans = [
        item.payload
        for item in items
        if item.type == "span"
        and item.payload.get("attributes", {}).get(ATTRIBUTE.SENTRY_OP) == OP.MCP_SERVER
    ]

    assert len(mcp_spans) == 1


@pytest.mark.asyncio
async def test_tool_handler_stdio(
    sentry_init,
    capture_items,
    stdio,
):
    """Test that synchronous tool handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    async def test_tool(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"result": "success", "value": 42}),
                )
            ],
            structured_content={"result": "success", "value": 42},
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool)

    items = capture_items("span")
    result = await stdio(
        server,
        method="tools/call",
        params={
            "name": "calculate",
            "arguments": {"x": 10, "y": 5},
        },
        request_id="req-123",
    )
    sentry_sdk.flush()

    assert _get_response(result).result["structuredContent"] == {
        "result": "success",
        "value": 42,
    }

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    assert span["name"] == "tools/call calculate"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "calculate"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "stdio"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "pipe"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-123"
    assert ATTRIBUTE.MCP_SESSION_ID not in data
    assert data["mcp.request.argument.x"] == "10"
    assert data["mcp.request.argument.y"] == "5"

    assert data[ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT] == json.dumps(
        {
            "result": "success",
            "value": 42,
        }
    )


@pytest.mark.asyncio
async def test_tool_handler_stdio_no_sensitive_data(
    sentry_init,
    capture_items,
    stdio,
):
    """Test that synchronous tool handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    async def test_tool(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"result": "success", "value": 42}),
                )
            ],
            structured_content={"result": "success", "value": 42},
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool)

    items = capture_items("span")
    result = await stdio(
        server,
        method="tools/call",
        params={
            "name": "calculate",
            "arguments": {"x": 10, "y": 5},
        },
        request_id="req-123",
    )
    sentry_sdk.flush()

    assert _get_response(result).result["structuredContent"] == {
        "result": "success",
        "value": 42,
    }

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    assert span["name"] == "tools/call calculate"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "calculate"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "stdio"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "pipe"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-123"
    assert ATTRIBUTE.MCP_SESSION_ID not in data

    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in data


@pytest.mark.asyncio
async def test_tool_handler_streamable_http(sentry_init, capture_items, json_rpc):
    """Test that async tool handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_async(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"status": "completed"}),
                )
            ]
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_async)

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )
    items = capture_items("span")
    session_id, result = json_rpc(
        app,
        method="tools/call",
        params={
            "name": "process",
            "arguments": {
                "data": "test",
            },
        },
        request_id="req-456",
    )
    sentry_sdk.flush()

    assert result.json()["result"]["content"][0]["text"] == json.dumps(
        {"status": "completed"}
    )
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    assert span["name"] == "tools/call process"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "process"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "http"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "tcp"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-456"
    assert data[ATTRIBUTE.MCP_SESSION_ID] == session_id
    assert data["mcp.request.argument.data"] == "test"

    assert data[ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT] == json.dumps(
        {"status": "completed"}
    )


@pytest.mark.asyncio
async def test_tool_handler_streamable_http_no_sensitive_data(
    sentry_init, capture_items, json_rpc
):
    """Test that async tool handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_async(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"status": "completed"}),
                )
            ]
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_async)

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )
    items = capture_items("span")
    session_id, result = json_rpc(
        app,
        method="tools/call",
        params={
            "name": "process",
            "arguments": {
                "data": "test",
            },
        },
        request_id="req-456",
    )
    sentry_sdk.flush()

    assert result.json()["result"]["content"][0]["text"] == json.dumps(
        {"status": "completed"}
    )
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    assert span["name"] == "tools/call process"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_TOOL_NAME] == "process"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "tools/call"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "http"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "tcp"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-456"
    assert data[ATTRIBUTE.MCP_SESSION_ID] == session_id

    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in data


@pytest.mark.asyncio
async def test_tool_handler_stateless_streamable_http(
    sentry_init,
    capture_items,
):
    """A stateless StreamableHTTP server is still reported as the http transport.

    Such a server issues no session id, so the client sends no
    `mcp-session-id` header. That says nothing about the transport.
    """
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def test_tool_async(ctx, params):
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_async)

    items = capture_items("span")

    # A stateless server accepts each request on its own, so there is no
    # handshake to replay and no session id to echo back.
    with TestClient(_streamable_http_app(server, stateless=True)) as client:
        response = client.post(
            "/mcp/",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {"name": "process", "arguments": {}},
                "id": "req-789",
            },
        )

    assert "mcp-session-id" not in response.headers

    sentry_sdk.flush()
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert data[ATTRIBUTE.MCP_TRANSPORT] == "http"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "tcp"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-789"
    assert ATTRIBUTE.MCP_SESSION_ID not in data


@pytest.mark.asyncio
async def test_tool_handler_with_error(sentry_init, capture_items, stdio):
    """Test that tool handler errors are captured properly"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def failing_tool(ctx, params):
        raise ValueError("Tool execution failed")

    server.add_request_handler("tools/call", CallToolRequestParams, failing_tool)

    items = capture_items("event", "span")
    result = await stdio(
        server,
        method="tools/call",
        params={
            "name": "bad_tool",
            "arguments": {},
        },
        request_id="req-error",
    )
    sentry_sdk.flush()

    resp = _get_response(result)

    assert "Tool execution failed" in resp.error.message

    error_payload = next(item.payload for item in items if item.type == "event")
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None

    assert error_payload["level"] == "error"
    assert error_payload["exception"]["values"][0]["type"] == "ValueError"
    assert error_payload["exception"]["values"][0]["value"] == "Tool execution failed"
    assert error_payload["exception"]["values"][0]["mechanism"]["type"] == "mcp"
    assert not error_payload["exception"]["values"][0]["mechanism"]["handled"]

    assert span["status"] == "error"


@pytest.mark.asyncio
async def test_prompt_handler_stdio(
    sentry_init,
    capture_items,
    stdio,
):
    """Test that synchronous prompt handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    prompt_result = GetPromptResult(
        description="A helpful test prompt",
        messages=[
            PromptMessage(
                role="user",
                content=TextContent(type="text", text="Tell me about Python"),
            ),
        ],
    )

    async def test_prompt(ctx, params):
        return prompt_result

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt)

    items = capture_items("span")
    result = await stdio(
        server,
        method="prompts/get",
        params={
            "name": "code_help",
            "arguments": {"language": "python"},
        },
        request_id="req-prompt",
    )
    sentry_sdk.flush()

    assert _get_response(result).result["messages"][0]["role"] == "user"
    assert (
        _get_response(result).result["messages"][0]["content"]["text"]
        == "Tell me about Python"
    )
    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    assert span["name"] == "prompts/get code_help"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_PROMPT_NAME] == "code_help"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "prompts/get"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "stdio"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-prompt"
    assert data["mcp.request.argument.language"] == "python"

    # Message count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 1

    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE] == "user"
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT] == "Tell me about Python"


@pytest.mark.asyncio
async def test_prompt_handler_stdio_no_sensitive_data(
    sentry_init,
    capture_items,
    stdio,
):
    """Test that synchronous prompt handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    prompt_result = GetPromptResult(
        description="A helpful test prompt",
        messages=[
            PromptMessage(
                role="user",
                content=TextContent(type="text", text="Tell me about Python"),
            ),
        ],
    )

    async def test_prompt(ctx, params):
        return prompt_result

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt)

    items = capture_items("span")
    result = await stdio(
        server,
        method="prompts/get",
        params={
            "name": "code_help",
            "arguments": {"language": "python"},
        },
        request_id="req-prompt",
    )
    sentry_sdk.flush()

    assert _get_response(result).result["messages"][0]["role"] == "user"
    assert (
        _get_response(result).result["messages"][0]["content"]["text"]
        == "Tell me about Python"
    )
    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    assert span["name"] == "prompts/get code_help"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.GEN_AI_PROMPT_NAME] == "code_help"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "prompts/get"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "stdio"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-prompt"

    # Message count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 1

    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE not in data
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT not in data


@pytest.mark.asyncio
async def test_prompt_handler_streamable_http(sentry_init, capture_items, json_rpc):
    """Test that async prompt handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    prompt_result = GetPromptResult(
        description="A helpful test prompt",
        messages=[
            PromptMessage(
                role="user",
                content=TextContent(type="text", text="You are a helpful assistant"),
            ),
            PromptMessage(
                role="user", content=TextContent(type="text", text="What is MCP?")
            ),
        ],
    )

    async def test_prompt_async(ctx, params):
        return prompt_result

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt_async)

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )
    items = capture_items("span")
    _, result = json_rpc(
        app,
        method="prompts/get",
        params={
            "name": "mcp_info",
            "arguments": {},
        },
        request_id="req-async-prompt",
    )
    sentry_sdk.flush()

    assert len(result.json()["result"]["messages"]) == 2
    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    assert span["name"] == "prompts/get mcp_info"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # For multi-message prompts, count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 2
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE not in data
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT not in data


@pytest.mark.asyncio
async def test_prompt_handler_streamable_http_no_sensitive_data(
    sentry_init, capture_items, json_rpc
):
    """Test that async prompt handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    prompt_result = GetPromptResult(
        description="A helpful test prompt",
        messages=[
            PromptMessage(
                role="user",
                content=TextContent(type="text", text="You are a helpful assistant"),
            ),
            PromptMessage(
                role="user", content=TextContent(type="text", text="What is MCP?")
            ),
        ],
    )

    async def test_prompt_async(ctx, params):
        return prompt_result

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt_async)

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )
    items = capture_items("span")
    _, result = json_rpc(
        app,
        method="prompts/get",
        params={
            "name": "mcp_info",
            "arguments": {},
        },
        request_id="req-async-prompt",
    )
    sentry_sdk.flush()

    assert len(result.json()["result"]["messages"]) == 2
    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    assert span["name"] == "prompts/get mcp_info"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # For multi-message prompts, count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 2
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE not in data
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT not in data


@pytest.mark.asyncio
async def test_prompt_handler_with_error(sentry_init, capture_items, stdio):
    """Test that prompt handler errors are captured"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def failing_prompt(ctx, params):
        raise RuntimeError("Prompt not found")

    server.add_request_handler("prompts/get", GetPromptRequestParams, failing_prompt)

    items = capture_items("event", "span")
    response = await stdio(
        server,
        method="prompts/get",
        params={
            "name": "code_help",
            "arguments": {"language": "python"},
        },
        request_id="req-error-prompt",
    )
    sentry_sdk.flush()

    assert _get_response(response).error.message == "Prompt not found"

    error_payload = next(item.payload for item in items if item.type == "event")
    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None

    assert error_payload["level"] == "error"
    assert error_payload["exception"]["values"][0]["type"] == "RuntimeError"
    assert error_payload["exception"]["values"][0]["mechanism"]["type"] == "mcp"
    assert not error_payload["exception"]["values"][0]["mechanism"]["handled"]
    assert span["status"] == "error"


@pytest.mark.asyncio
async def test_resource_handler_stdio(sentry_init, capture_items, stdio):
    """Test that synchronous resource handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def test_resource(ctx, params):
        return ReadResourceResult(
            contents=[
                TextResourceContents(
                    uri=str(params.uri),
                    text=json.dumps({"content": "file contents"}),
                    mime_type="text/plain",
                )
            ]
        )

    server.add_request_handler(
        "resources/read", ReadResourceRequestParams, test_resource
    )

    items = capture_items("span")
    result = await stdio(
        server,
        method="resources/read",
        params={
            "uri": "file:///path/to/file.txt",
        },
        request_id="req-resource",
    )
    sentry_sdk.flush()

    assert _get_response(result).result["contents"][0]["text"] == json.dumps(
        {"content": "file contents"},
    )
    span = _find_mcp_span(items, method_name="resources/read")
    assert span is not None
    assert span["name"] == "resources/read file:///path/to/file.txt"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    # Check span data
    assert data[ATTRIBUTE.MCP_RESOURCE_URI] == "file:///path/to/file.txt"
    assert data[ATTRIBUTE.MCP_METHOD_NAME] == "resources/read"
    assert data[ATTRIBUTE.MCP_TRANSPORT] == "stdio"
    assert data[ATTRIBUTE.MCP_REQUEST_ID] == "req-resource"
    assert data[ATTRIBUTE.MCP_RESOURCE_PROTOCOL] == "file"
    # Resources don't capture result content
    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in data


@pytest.mark.asyncio
async def test_resource_handler_streamable_http(sentry_init, capture_items, json_rpc):
    """Test that async resource handlers create proper spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def test_resource_async(ctx, params):
        return ReadResourceResult(
            contents=[
                TextResourceContents(
                    uri=str(params.uri),
                    text=json.dumps({"data": "resource data"}),
                    mime_type="text/plain",
                )
            ]
        )

    server.add_request_handler(
        "resources/read", ReadResourceRequestParams, test_resource_async
    )

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )
    items = capture_items("span")
    session_id, result = json_rpc(
        app,
        method="resources/read",
        params={
            "uri": "https://example.com/resource",
        },
        request_id="req-async-resource",
    )
    sentry_sdk.flush()

    assert result.json()["result"]["contents"][0]["text"] == json.dumps(
        {"data": "resource data"}
    )
    span = _find_mcp_span(items, method_name="resources/read")
    assert span is not None
    assert span["name"] == "resources/read https://example.com/resource"
    data = span["attributes"]
    assert data[ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER
    assert data[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.mcp"

    assert data[ATTRIBUTE.MCP_RESOURCE_URI] == "https://example.com/resource"
    assert data[ATTRIBUTE.MCP_RESOURCE_PROTOCOL] == "https"
    assert data[ATTRIBUTE.MCP_SESSION_ID] == session_id


@pytest.mark.asyncio
async def test_resource_handler_with_error(sentry_init, capture_items, stdio):
    """Test that resource handler errors are captured"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def failing_resource(ctx, params):
        raise FileNotFoundError("Resource not found")

    server.add_request_handler(
        "resources/read", ReadResourceRequestParams, failing_resource
    )

    items = capture_items("event", "span")
    await stdio(
        server,
        method="resources/read",
        params={
            "uri": "file:///missing.txt",
        },
        request_id="req-error-resource",
    )
    sentry_sdk.flush()

    error_payload = next(item.payload for item in items if item.type == "event")
    span = _find_mcp_span(items, method_name="resources/read")
    assert span is not None

    assert error_payload["level"] == "error"
    assert error_payload["exception"]["values"][0]["type"] == "FileNotFoundError"
    assert error_payload["exception"]["values"][0]["mechanism"]["type"] == "mcp"
    assert not error_payload["exception"]["values"][0]["mechanism"]["handled"]
    assert span["status"] == "error"


@pytest.mark.asyncio
async def test_tool_result_extraction_tuple(
    sentry_init,
    capture_items,
    stdio,
):
    """Test extraction of tool results from tuple format (UnstructuredContent, StructuredContent)"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_tuple(ctx, params):
        return CallToolResult(
            content=[TextContent(type="text", text="Result text")],
            structured_content={"key": "value", "count": 5},
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_tuple)

    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={
            "name": "calculate",
            "arguments": {},
        },
        request_id="req-tuple",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert data[ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT] == json.dumps(
        {
            "key": "value",
            "count": 5,
        }
    )


@pytest.mark.asyncio
async def test_tool_result_extraction_tuple_no_sensitive_data(
    sentry_init,
    capture_items,
    stdio,
):
    """Test extraction of tool results from tuple format (UnstructuredContent, StructuredContent)"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_tuple(ctx, params):
        return CallToolResult(
            content=[TextContent(type="text", text="Result text")],
            structured_content={"key": "value", "count": 5},
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_tuple)

    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={
            "name": "calculate",
            "arguments": {},
        },
        request_id="req-tuple",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in data


@pytest.mark.asyncio
async def test_tool_result_extraction_unstructured(
    sentry_init,
    capture_items,
    stdio,
):
    """Test extraction of tool results from UnstructuredContent (list of content blocks)"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_unstructured(ctx, params):
        return CallToolResult(
            content=[
                TextContent(type="text", text="First part"),
                TextContent(type="text", text="Second part"),
            ]
        )

    server.add_request_handler(
        "tools/call", CallToolRequestParams, test_tool_unstructured
    )

    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={
            "name": "text_tool",
            "arguments": {},
        },
        request_id="req-unstructured",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert data[ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT] == "First part Second part"


@pytest.mark.asyncio
async def test_tool_result_extraction_unstructured_no_sensitive_data(
    sentry_init,
    capture_items,
    stdio,
):
    """Test extraction of tool results from UnstructuredContent (list of content blocks)"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    async def test_tool_unstructured(ctx, params):
        return CallToolResult(
            content=[
                TextContent(type="text", text="First part"),
                TextContent(type="text", text="Second part"),
            ]
        )

    server.add_request_handler(
        "tools/call", CallToolRequestParams, test_tool_unstructured
    )

    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={
            "name": "text_tool",
            "arguments": {},
        },
        request_id="req-unstructured",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert ATTRIBUTE.GEN_AI_TOOL_CALL_RESULT not in data


@pytest.mark.asyncio
async def test_multiple_handlers(sentry_init, capture_items, stdio):
    """Test that multiple handler calls create multiple spans"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def tool_handler(ctx, params):
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps({"result": params.name}),
                )
            ]
        )

    async def prompt_handler(ctx, params):
        return GetPromptResult(
            description="A test prompt",
            messages=[
                PromptMessage(
                    role="user",
                    content=TextContent(type="text", text="Test prompt"),
                )
            ],
        )

    server.add_request_handler("tools/call", CallToolRequestParams, tool_handler)
    server.add_request_handler("prompts/get", GetPromptRequestParams, prompt_handler)

    items = capture_items("span")
    tx_ctx = sentry_sdk.start_span(name="mcp tx")

    with tx_ctx:
        await stdio(
            server,
            method="tools/call",
            params={
                "name": "tool_a",
                "arguments": {},
            },
            request_id="req-multi",
        )

        await stdio(
            server,
            method="tools/call",
            params={
                "name": "tool_b",
                "arguments": {},
            },
            request_id="req-multi",
        )

        await stdio(
            server,
            method="prompts/get",
            params={
                "name": "prompt_a",
                "arguments": {},
            },
            request_id="req-multi",
        )
    sentry_sdk.flush()
    mcp_spans = [
        item.payload
        for item in items
        if item.type == "span"
        and item.payload.get("attributes", {}).get(ATTRIBUTE.SENTRY_OP) == OP.MCP_SERVER
    ]
    assert len(mcp_spans) == 3
    assert all(s["attributes"][ATTRIBUTE.SENTRY_OP] == OP.MCP_SERVER for s in mcp_spans)
    span_names = [s["name"] for s in mcp_spans]
    assert "tools/call tool_a" in span_names
    assert "tools/call tool_b" in span_names
    assert "prompts/get prompt_a" in span_names


@pytest.mark.asyncio
async def test_prompt_with_dict_result(
    sentry_init,
    capture_items,
    stdio,
):
    """Test prompt handler with dict result instead of GetPromptResult object"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    server = Server("test-server")

    async def test_prompt_dict(ctx, params):
        return GetPromptResult(
            messages=[
                PromptMessage(
                    role="user",
                    content=TextContent(type="text", text="Hello from dict"),
                )
            ]
        )

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt_dict)

    items = capture_items("span")
    await stdio(
        server,
        method="prompts/get",
        params={
            "name": "dict_prompt",
            "arguments": {},
        },
        request_id="req-dict-prompt",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    data = span["attributes"]

    # Message count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 1

    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE] == "user"
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT] == "Hello from dict"


@pytest.mark.asyncio
async def test_prompt_with_dict_result_no_sensitive_data(
    sentry_init,
    capture_items,
    stdio,
):
    """Test prompt handler with dict result instead of GetPromptResult object"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    server = Server("test-server")

    async def test_prompt_dict(ctx, params):
        return GetPromptResult(
            messages=[
                PromptMessage(
                    role="user",
                    content=TextContent(type="text", text="Hello from dict"),
                )
            ]
        )

    server.add_request_handler("prompts/get", GetPromptRequestParams, test_prompt_dict)

    items = capture_items("span")
    await stdio(
        server,
        method="prompts/get",
        params={
            "name": "dict_prompt",
            "arguments": {},
        },
        request_id="req-dict-prompt",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="prompts/get")
    assert span is not None
    data = span["attributes"]

    # Message count is always captured
    assert data[ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_COUNT] == 1

    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_ROLE not in data
    assert ATTRIBUTE.MCP_PROMPT_RESULT_MESSAGE_CONTENT not in data


@pytest.mark.asyncio
async def test_tool_with_complex_arguments(sentry_init, capture_items, stdio):
    """Test tool handler with complex nested arguments"""
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "mcp": {
                "inputs": True,
                "outputs": True,
            },
        },
    )

    server = Server("test-server")

    async def test_tool_complex(ctx, params):
        return CallToolResult(content=[TextContent(type="text", text="processed")])

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool_complex)

    complex_args = {
        "nested": {"key": "value", "list": [1, 2, 3]},
        "string": "test",
        "number": 42,
    }
    items = capture_items("span")
    await stdio(
        server,
        method="tools/call",
        params={
            "name": "complex_tool",
            "arguments": complex_args,
        },
        request_id="req-complex",
    )
    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    # Complex arguments should be serialized
    assert data["mcp.request.argument.nested"] == json.dumps(
        {"key": "value", "list": [1, 2, 3]}
    )
    assert data["mcp.request.argument.string"] == "test"
    assert data["mcp.request.argument.number"] == "42"


@pytest.mark.asyncio
async def test_sse_transport_detection_v2(sentry_init, capture_items, json_rpc_sse):
    """Test that SSE transport is detected on MCP v2.

    In v2 the request context is carried by the ServerRequestContext built per
    request (request=metadata.request_context), and the SSE session id rides the
    `?session_id=` query parameter.

    Note: only transport/session detection is asserted. Sentry scope propagation
    is wired through StreamableHTTPServerTransport.handle_request, not SSE, so the
    SSE path does not get scope override.
    """
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")
    sse = SseServerTransport("/messages/")

    sse_connection_closed = asyncio.Event()

    async def handle_sse(request):
        async with sse.connect_sse(
            request.scope, request.receive, request._send
        ) as streams:
            async with anyio.create_task_group() as tg:

                async def run_server():
                    await server.run(
                        streams[0], streams[1], server.create_initialization_options()
                    )

                tg.start_soon(run_server)

        sse_connection_closed.set()
        return Response()

    app = Starlette(
        routes=[
            Route("/sse", endpoint=handle_sse, methods=["GET"]),
            Mount("/messages/", app=sse.handle_post_message),
        ],
    )

    async def test_tool(ctx, params):
        return CallToolResult(
            content=[TextContent(type="text", text="success")],
            structured_content={"result": "success"},
        )

    server.add_request_handler("tools/call", CallToolRequestParams, test_tool)
    items = capture_items("span")

    keep_sse_alive = asyncio.Event()
    app_task, session_id, result = await json_rpc_sse(
        app,
        method="tools/call",
        params={
            "name": "sse_tool",
            "arguments": {},
        },
        request_id="req-sse-v2",
        keep_sse_alive=keep_sse_alive,
    )

    await sse_connection_closed.wait()
    await app_task

    assert result["result"]["structuredContent"] == {"result": "success"}
    sentry_sdk.flush()
    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None
    data = span["attributes"]

    assert data[ATTRIBUTE.MCP_TRANSPORT] == "sse"
    assert data[ATTRIBUTE.NETWORK_TRANSPORT] == "tcp"
    assert data[ATTRIBUTE.MCP_SESSION_ID] == session_id


@pytest.mark.asyncio
async def test_streamable_http_scope_propagation(sentry_init, capture_items, json_rpc):
    """Errors raised inside an HTTP handler attach to the MCP transaction's trace.

    StreamableHTTPServerTransport.handle_request stashes the active isolation and
    current scopes in the ASGI scope state; the handler wrapper then re-activates
    them so the span (and any captured error) belongs to the same trace as the
    HTTP request.
    """
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def failing_tool(ctx, params):
        raise ValueError("Tool execution failed")

    server.add_request_handler("tools/call", CallToolRequestParams, failing_tool)

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
    )

    app = Starlette(
        routes=[
            Mount("/mcp", app=session_manager.handle_request),
        ],
        lifespan=lambda app: session_manager.run(),
    )

    items = capture_items("event", "span")
    json_rpc(
        app,
        method="tools/call",
        params={"name": "bad_tool", "arguments": {}},
        request_id="req-scope",
    )

    (error_event,) = (item.payload for item in items if item.type == "event")
    assert error_event["exception"]["values"][0]["type"] == "ValueError"
    assert error_event["exception"]["values"][0]["mechanism"]["type"] == "mcp"
    assert not error_event["exception"]["values"][0]["mechanism"]["handled"]

    sentry_sdk.flush()

    span = _find_mcp_span(items, method_name="tools/call")
    assert span is not None

    # The captured error shares the trace of the MCP span, proving the
    # handler executed under the propagated request scope.
    assert error_event["contexts"]["trace"]["trace_id"] == span["trace_id"]


@pytest.mark.asyncio
async def test_mcp_middleware_noop_when_integration_disabled(
    sentry_init, capture_items, json_rpc
):
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )

    server = Server("test-server")

    async def failing_tool(ctx, params):
        raise ValueError("Tool execution failed")

    server.add_request_handler("tools/call", CallToolRequestParams, failing_tool)

    # Re-initialize without MCPIntegration after the server middleware is installed.
    sentry_init(
        default_integrations=False,
        integrations=[],
        traces_sample_rate=1.0,
    )

    app = _streamable_http_app(server)
    items = capture_items("event", "span")
    json_rpc(
        app,
        method="tools/call",
        params={"name": "bad_tool", "arguments": {"secret": "123"}},
        request_id="req-disabled",
    )

    sentry_sdk.flush()
    assert _find_mcp_span(items, method_name="tools/call") is None
    assert [item for item in items if item.type == "event"] == []


@pytest.mark.asyncio
async def test_mcp_middleware_uses_restored_http_scope_client(
    sentry_init, capture_items
):
    sentry_init(
        integrations=[MCPIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("event", "span")
    enabled_client = sentry_sdk.get_client()
    enabled_isolation_scope = sentry_sdk.get_isolation_scope().fork()
    enabled_current_scope = sentry_sdk.get_current_scope().fork()
    enabled_isolation_scope.set_client(enabled_client)

    # Outer session task runs with MCPIntegration disabled, while the HTTP
    # request carries scopes referencing an MCP-enabled client.
    sentry_init(
        default_integrations=False,
        integrations=[],
        traces_sample_rate=1.0,
    )

    request = SimpleNamespace(
        scope={
            "state": {
                "sentry_sdk.isolation_scope": enabled_isolation_scope,
                "sentry_sdk.current_scope": enabled_current_scope,
            }
        },
        headers={},
    )
    ctx = SimpleNamespace(
        method="resources/read",
        params={"uri": "test://resource"},
        request_id="req-restored",
        request=request,
    )

    async def failing_resource(_ctx):
        raise ValueError("Resource read failed")

    with pytest.raises(ValueError, match="Resource read failed"):
        await _sentry_middleware(ctx, failing_resource)

    enabled_client.flush()
    span = _find_mcp_span(items, method_name="resources/read")
    assert span is not None
    assert span["attributes"][ATTRIBUTE.MCP_RESOURCE_URI] == "test://resource"
    (error_event,) = (item.payload for item in items if item.type == "event")
    assert error_event["exception"]["values"][0]["type"] == "ValueError"
