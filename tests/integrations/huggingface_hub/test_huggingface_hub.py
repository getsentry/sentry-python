import re
from typing import TYPE_CHECKING

import pytest
from huggingface_hub import InferenceClient
from sentry_conventions.attributes import ATTRIBUTE_NAMES

import sentry_sdk
from sentry_sdk.integrations.huggingface_hub import HuggingfaceHubIntegration
from sentry_sdk.utils import package_version, safe_serialize
from tests.conftest import ApproxDict

try:
    from huggingface_hub.utils._errors import HfHubHTTPError
except ImportError:
    from huggingface_hub.errors import HfHubHTTPError


if TYPE_CHECKING:
    from typing import Any


HF_VERSION = package_version("huggingface-hub")


MODEL_ENDPOINT = "https://huggingface.co/api/models/{model_name}"
INFERENCE_ENDPOINT = "https://router.huggingface.co/hf-inference/models/{model_name}"


@pytest.fixture
def mock_hf_text_generation_api(httpx2_mock):
    """Mock HuggingFace text generation API"""

    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=re.compile(
            MODEL_ENDPOINT.format(model_name=model_name)
            + r"(\?expand=inferenceProviderMapping)?"
        ),
        json={
            "id": model_name,
            "pipeline_tag": "text-generation",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "text-generation",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name),
        json={
            "generated_text": "[mocked] Hello! How can i help you?",
            "details": {
                "finish_reason": "length",
                "generated_tokens": 10,
                "prefill": [],
                "tokens": [],
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_api_with_errors(httpx2_mock):
    """Mock HuggingFace API that always raises errors for any request"""

    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={"error": "Model not found"},
        content=None,
        status_code=404,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name),
        json={"error": "Internal server error", "message": "Something went wrong"},
        content=None,
        status_code=500,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name) + "/v1/chat/completions",
        json={"error": "Internal server error", "message": "Something went wrong"},
        content=None,
        status_code=500,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url="https://huggingface.co/api/models/test-model-error",
        json={"error": "Generic model error"},
        content=None,
        status_code=500,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_text_generation_api_streaming(httpx2_mock):
    """Mock streaming HuggingFace text generation API"""
    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={
            "id": model_name,
            "pipeline_tag": "text-generation",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "text-generation",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    # Mock text generation endpoint for streaming
    streaming_response = b'data:{"token":{"id":1, "special": false, "text": "the mocked "}}\n\ndata:{"token":{"id":2, "special": false, "text": "model response"}, "details":{"finish_reason": "length", "generated_tokens": 10, "seed": 0}}\n\n'

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name),
        json=None,
        content=streaming_response,
        status_code=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_chat_completion_api(httpx2_mock):
    """Mock HuggingFace chat completion API"""
    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={
            "id": model_name,
            "pipeline_tag": "conversational",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "conversational",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name) + "/v1/chat/completions",
        json={
            "id": "xyz-123",
            "created": 1234567890,
            "model": f"{model_name}-123",
            "system_fingerprint": "fp_123",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "[mocked] Hello! How can I help you today?",
                    },
                }
            ],
            "usage": {
                "completion_tokens": 8,
                "prompt_tokens": 10,
                "total_tokens": 18,
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_chat_completion_api_tools(httpx2_mock):
    """Mock HuggingFace chat completion API with tool calls."""
    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={
            "id": model_name,
            "pipeline_tag": "conversational",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "conversational",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name) + "/v1/chat/completions",
        json={
            "id": "xyz-123",
            "created": 1234567890,
            "model": f"{model_name}-123",
            "system_fingerprint": "fp_123",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call_123",
                                "type": "function",
                                "function": {
                                    "name": "get_weather",
                                    "arguments": {"location": "Paris"},
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {
                "completion_tokens": 8,
                "prompt_tokens": 10,
                "total_tokens": 18,
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_chat_completion_api_streaming(httpx2_mock):
    """Mock streaming HuggingFace chat completion API"""
    model_name = "test-model"

    httpx2_mock.add_response(
        method="POST",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={
            "id": model_name,
            "pipeline_tag": "conversational",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "conversational",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    streaming_chat_response = (
        b'data:{"id":"xyz-123","created":1234567890,"model":"test-model-123","system_fingerprint":"fp_123","choices":[{"delta":{"role":"assistant","content":"the mocked "},"index":0,"finish_reason":null}],"usage":null}\n\n'
        b'data:{"id":"xyz-124","created":1234567890,"model":"test-model-123","system_fingerprint":"fp_123","choices":[{"delta":{"role":"assistant","content":"model response"},"index":0,"finish_reason":"stop"}],"usage":{"prompt_tokens":183,"completion_tokens":14,"total_tokens":197}}\n\n'
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name) + "/v1/chat/completions",
        json=None,
        content=streaming_chat_response,
        status_code=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.fixture
def mock_hf_chat_completion_api_streaming_tools(httpx2_mock):
    """Mock streaming HuggingFace chat completion API with tool calls."""
    model_name = "test-model"

    httpx2_mock.add_response(
        method="GET",
        url=MODEL_ENDPOINT.format(model_name=model_name),
        json={
            "id": model_name,
            "pipeline_tag": "conversational",
            "inferenceProviderMapping": {
                "hf-inference": {
                    "status": "live",
                    "providerId": model_name,
                    "task": "conversational",
                }
            },
        },
        content=None,
        status_code=200,
        headers=None,
        is_optional=True,
        is_reusable=True,
    )

    # Mock chat completion streaming endpoint
    streaming_chat_response = (
        b'data:{"id":"xyz-123","created":1234567890,"model":"test-model-123","system_fingerprint":"fp_123","choices":[{"delta":{"role":"assistant","content":"response with tool calls follows"},"index":0,"finish_reason":null}],"usage":null}\n\n'
        b'data:{"id":"xyz-124","created":1234567890,"model":"test-model-123","system_fingerprint":"fp_123","choices":[{"delta":{"role":"assistant","tool_calls": [{"id": "call_123","type": "function","function": {"name": "get_weather", "arguments": {"location": "Paris"}}}]},"index":0,"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":183,"completion_tokens":14,"total_tokens":197}}\n\n'
    )

    httpx2_mock.add_response(
        method="POST",
        url=INFERENCE_ENDPOINT.format(model_name=model_name) + "/v1/chat/completions",
        json={"error": "Model not found"},
        content=streaming_chat_response,
        status_code=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
        is_optional=True,
        is_reusable=True,
    )

    yield httpx2_mock


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_text_generation(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model")
    items = capture_items("span")

    client.text_generation(
        "Hello",
        stream=False,
        details=True,
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.text_completion"
    assert span["name"] == "text_completion test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "text_completion",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "length",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: False,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 10,
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.text_completion",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = "Hello"
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT] = (
        "[mocked] Hello! How can i help you?"
    )

    assert span["attributes"] == ApproxDict(expected_data)

    # text generation does not set the response model
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL not in span["attributes"]


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_text_generation_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model")
    items = capture_items("span")

    client.text_generation(
        "Hello",
        stream=False,
        details=True,
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.text_completion"
    assert span["name"] == "text_completion test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "text_completion",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "length",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: False,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 10,
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.text_completion",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data

    assert span["attributes"] == ApproxDict(expected_data)

    # text generation does not set the response model
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL not in span["attributes"]


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_text_generation_streaming(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api_streaming: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model")
    items = capture_items("span")

    for _ in client.text_generation(
        prompt="Hello",
        stream=True,
        details=True,
    ):
        pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.text_completion"
    assert span["name"] == "text_completion test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "text_completion",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "length",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 10,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.text_completion",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = "Hello"
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT] = "the mocked model response"

    assert span["attributes"] == ApproxDict(expected_data)

    # text generation does not set the response model
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL not in span["attributes"]


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_text_generation_streaming_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api_streaming: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model")
    items = capture_items("span")

    for _ in client.text_generation(
        prompt="Hello",
        stream=True,
        details=True,
    ):
        pass

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.text_completion"
    assert span["name"] == "text_completion test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "text_completion",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "length",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 10,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.text_completion",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data

    assert span["attributes"] == ApproxDict(expected_data)

    # text generation does not set the response model
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL not in span["attributes"]


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_chat_completion(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")
    items = capture_items("span")

    client.chat_completion(
        messages=[
            {
                "role": "user",
                "content": "Message demonstrating the absence of truncation.",
            },
            {"role": "user", "content": "Hello!"},
        ],
        stream=False,
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "stop",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: False,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS: 10,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS: 8,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 18,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = safe_serialize(
        [
            {
                "role": "user",
                "content": "Message demonstrating the absence of truncation.",
            },
            {"role": "user", "content": "Hello!"},
        ]
    )
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT] = (
        "[mocked] Hello! How can I help you today?"
    )

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_chat_completion_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")
    items = capture_items("span")

    client.chat_completion(
        messages=[
            {
                "role": "user",
                "content": "Message demonstrating the absence of truncation.",
            },
            {"role": "user", "content": "Hello!"},
        ],
        stream=False,
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "stop",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: False,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS: 10,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS: 8,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 18,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_chat_completion_streaming(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_streaming: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")
    items = capture_items("span")

    _ = list(
        client.chat_completion(
            [
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {"role": "user", "content": "Hello!"},
            ],
            stream=True,
        )
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "stop",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }
    # usage is not available in older versions of the library
    if HF_VERSION and HF_VERSION >= (0, 26, 0):
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] = 183
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] = 14
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] = 197

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = safe_serialize(
        [
            {
                "role": "user",
                "content": "Message demonstrating the absence of truncation.",
            },
            {"role": "user", "content": "Hello!"},
        ]
    )
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT] = "the mocked model response"

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_chat_completion_streaming_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_streaming: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")
    items = capture_items("span")

    _ = list(
        client.chat_completion(
            [
                {
                    "role": "user",
                    "content": "Message demonstrating the absence of truncation.",
                },
                {"role": "user", "content": "Hello!"},
            ],
            stream=True,
        )
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "stop",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }
    # usage is not available in older versions of the library
    if HF_VERSION and HF_VERSION >= (0, 26, 0):
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] = 183
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] = 14
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] = 197

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_chat_completion_api_error(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_api_with_errors: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
    )

    client = InferenceClient(model="test-model", provider="hf-inference")
    items = capture_items("event", "span")

    with pytest.raises(HfHubHTTPError):
        client.chat_completion(
            messages=[{"role": "user", "content": "Hello!"}],
        )

    (error,) = (item.payload for item in items if item.type == "event")

    assert len(error["exception"]["values"]) == 2
    assert error["exception"]["values"][0]["mechanism"]["type"] == "chained"
    assert error["exception"]["values"][-1]["mechanism"]["type"] == "huggingface_hub"
    assert not error["exception"]["values"][-1]["mechanism"]["handled"]

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )
    assert span["status"] == "error"

    assert error["contexts"]["trace"]["trace_id"] == span["trace_id"]
    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }
    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_span_status_error(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_api_with_errors: "Any",
) -> None:
    client = InferenceClient(model="test-model", provider="hf-inference")

    sentry_init(
        traces_sample_rate=1.0,
    )
    items = capture_items("event", "span")

    with pytest.raises(HfHubHTTPError):
        client.chat_completion(
            messages=[{"role": "user", "content": "Hello!"}],
        )

    (error,) = [item.payload for item in items if item.type == "event"]
    assert error["level"] == "error"

    sentry_sdk.flush()
    spans = [item.payload for item in items if item.type == "span"]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None
    assert span["status"] == "error"


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_chat_completion_with_tools(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_tools: "Any",
):
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
    ]
    items = capture_items("span")

    client.chat_completion(  # type: ignore[call-overload]
        messages=[{"role": "user", "content": "What is the weather in Paris?"}],
        tools=tools,
        tool_choice="auto",
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS: '[{"type": "function", "function": {"name": "get_weather", "description": "Get current weather", "parameters": {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}}}]',
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "tool_calls",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS: 10,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS: 8,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 18,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = (
        '[{"role": "user", "content": "What is the weather in Paris?"}]'
    )
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS] = (
        '[{"function": {"arguments": {"location": "Paris"}, "name": "get_weather", "description": "None"}, "id": "call_123", "type": "function"}]'
    )

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_chat_completion_with_tools_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_tools: "Any",
):
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
    ]
    items = capture_items("span")

    client.chat_completion(  # type: ignore[call-overload]
        messages=[{"role": "user", "content": "What is the weather in Paris?"}],
        tools=tools,
        tool_choice="auto",
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "tool_calls",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS: 10,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS: 8,
        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS: 18,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS not in span["attributes"]

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
def test_chat_completion_streaming_with_tools(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_streaming_tools: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
    ]
    items = capture_items("span")

    _ = list(
        client.chat_completion(  # type: ignore[call-overload]
            messages=[{"role": "user", "content": "What is the weather in Paris?"}],
            stream=True,
            tools=tools,
            tool_choice="auto",
        )
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS: '[{"type": "function", "function": {"name": "get_weather", "description": "Get current weather", "parameters": {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}}}]',
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "tool_calls",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    if HF_VERSION and HF_VERSION >= (0, 26, 0):
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] = 183
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] = 14
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] = 197

    expected_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES] = (
        '[{"role": "user", "content": "What is the weather in Paris?"}]'
    )
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT] = (
        "response with tool calls follows"
    )
    expected_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS] = (
        '[{"function": {"arguments": {"location": "Paris"}, "name": "get_weather"}, "id": "call_123", "type": "function", "index": "None"}]'
    )

    assert span["attributes"] == ApproxDict(expected_data)


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
def test_chat_completion_streaming_with_tools_no_sensitive_data(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_streaming_tools: "Any",
) -> None:
    sentry_init(
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
        integrations=[HuggingfaceHubIntegration()],
    )

    client = InferenceClient(model="test-model", provider="hf-inference")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
    ]
    items = capture_items("span")

    _ = list(
        client.chat_completion(  # type: ignore[call-overload]
            messages=[{"role": "user", "content": "What is the weather in Paris?"}],
            stream=True,
            tools=tools,
            tool_choice="auto",
        )
    )

    sentry_sdk.flush()
    spans = [item.payload for item in items]
    span = None
    for sp in spans:
        if ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"] and sp["attributes"][
            ATTRIBUTE_NAMES.SENTRY_OP
        ].startswith("gen_ai"):
            assert span is None, "there is exactly one gen_ai span"
            span = sp
        elif ATTRIBUTE_NAMES.SENTRY_OP in sp["attributes"]:
            # there should be no other spans, just the gen_ai span
            # and optionally some http.client spans from talking to the hf api
            assert sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "http.client"

    assert span is not None

    assert span["attributes"][ATTRIBUTE_NAMES.SENTRY_OP] == "gen_ai.chat"
    assert span["name"] == "chat test-model"
    assert (
        span["attributes"][ATTRIBUTE_NAMES.SENTRY_ORIGIN] == "auto.ai.huggingface_hub"
    )

    expected_data = {
        ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME: "chat",
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL: "test-model",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS: "tool_calls",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL: "test-model-123",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING: True,
        ATTRIBUTE_NAMES.SENTRY_ENVIRONMENT: "production",
        ATTRIBUTE_NAMES.SENTRY_OP: "gen_ai.chat",
        ATTRIBUTE_NAMES.SENTRY_ORIGIN: "auto.ai.huggingface_hub",
    }

    if HF_VERSION and HF_VERSION >= (0, 26, 0):
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] = 183
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] = 14
        expected_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] = 197

    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS not in expected_data
    assert ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS not in span["attributes"]

    assert span["attributes"] == ApproxDict(expected_data)


DATA_COLLECTION_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather",
            "parameters": {
                "type": "object",
                "properties": {"location": {"type": "string"}},
                "required": ["location"],
            },
        },
    }
]


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
@pytest.mark.parametrize(
    "data_collection,expected_present,expected_absent",
    [
        pytest.param(
            {"gen_ai": {"inputs": True, "outputs": False}},
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
            ],
            id="gen-ai-inputs-enabled-outputs-disabled",
        ),
        pytest.param(
            {"gen_ai": {"inputs": False, "outputs": True}},
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
            ],
            id="gen-ai-outputs-enabled-inputs-disabled",
        ),
    ],
)
def test_text_generation_data_collection(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api: "Any",
    data_collection: "Any",
    expected_present: "Any",
    expected_absent: "Any",
) -> None:
    sentry_init_kwargs = dict(
        traces_sample_rate=1.0,
        integrations=[HuggingfaceHubIntegration()],
    )
    if data_collection is not None:
        sentry_init_kwargs["data_collection"] = data_collection

    sentry_init(**sentry_init_kwargs)

    client = InferenceClient(model="test-model")

    captured = capture_items("span")

    client.text_generation("Hello", stream=False, details=True)
    sentry_sdk.flush()
    spans = [item.payload for item in captured]
    (span,) = [
        sp
        for sp in spans
        if sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP].startswith("gen_ai")
    ]
    span_data = span["attributes"]

    expected_values = {
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES: "Hello",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT: "[mocked] Hello! How can i help you?",
    }

    for key in expected_present:
        assert key in span_data, f"{key} should have been collected"
        assert span_data[key] == expected_values[key]

    for key in expected_absent:
        assert key not in span_data, f"{key} should not have been collected"

    assert span_data[ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME] == "text_completion"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL] == "test-model"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS] == "length"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] == 10


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
@pytest.mark.parametrize(
    "data_collection,expected_present,expected_absent",
    [
        pytest.param(
            {"gen_ai": {"inputs": True, "outputs": False}},
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
            ],
            id="gen-ai-inputs-enabled-outputs-disabled",
        ),
        pytest.param(
            {"gen_ai": {"inputs": False, "outputs": True}},
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
            ],
            id="gen-ai-outputs-enabled-inputs-disabled",
        ),
    ],
)
def test_text_generation_streaming_data_collection(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_text_generation_api_streaming: "Any",
    data_collection: "Any",
    expected_present: "Any",
    expected_absent: "Any",
) -> None:
    sentry_init_kwargs = dict(
        traces_sample_rate=1.0,
        integrations=[HuggingfaceHubIntegration()],
    )
    if data_collection is not None:
        sentry_init_kwargs["data_collection"] = data_collection

    sentry_init(**sentry_init_kwargs)

    client = InferenceClient(model="test-model")

    captured = capture_items("span")

    for _ in client.text_generation(prompt="Hello", stream=True, details=True):
        pass
    sentry_sdk.flush()
    spans = [item.payload for item in captured]
    (span,) = [
        sp
        for sp in spans
        if sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP].startswith("gen_ai")
    ]
    span_data = span["attributes"]

    expected_values = {
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES: "Hello",
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT: "the mocked model response",
    }

    for key in expected_present:
        assert key in span_data, f"{key} should have been collected"
        assert span_data[key] == expected_values[key]

    for key in expected_absent:
        assert key not in span_data, f"{key} should not have been collected"

    assert span_data[ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME] == "text_completion"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL] == "test-model"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS] == "length"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING] is True
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] == 10


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
@pytest.mark.parametrize(
    "data_collection,expected_present,expected_absent",
    [
        pytest.param(
            {"gen_ai": {"inputs": True, "outputs": False}},
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS,
            ],
            id="gen-ai-inputs-enabled-outputs-disabled",
        ),
        pytest.param(
            {"gen_ai": {"inputs": False, "outputs": True}},
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS,
            ],
            id="gen-ai-outputs-enabled-inputs-disabled",
        ),
    ],
)
def test_chat_completion_data_collection_tools(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_tools: "Any",
    data_collection: "Any",
    expected_present: "Any",
    expected_absent: "Any",
) -> None:
    sentry_init_kwargs = dict(
        traces_sample_rate=1.0,
        integrations=[HuggingfaceHubIntegration()],
    )
    if data_collection is not None:
        sentry_init_kwargs["data_collection"] = data_collection

    sentry_init(**sentry_init_kwargs)

    client = InferenceClient(model="test-model", provider="hf-inference")

    captured = capture_items("span")

    client.chat_completion(  # type: ignore[call-overload]
        messages=[{"role": "user", "content": "What is the weather in Paris?"}],
        tools=DATA_COLLECTION_TOOLS,
        tool_choice="auto",
    )
    sentry_sdk.flush()
    spans = [item.payload for item in captured]
    (span,) = [
        sp
        for sp in spans
        if sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP].startswith("gen_ai")
    ]
    span_data = span["attributes"]

    expected_values = {
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS: '[{"type": "function", "function": {"name": "get_weather", "description": "Get current weather", "parameters": {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}}}]',
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES: '[{"role": "user", "content": "What is the weather in Paris?"}]',
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS: '[{"function": {"arguments": {"location": "Paris"}, "name": "get_weather", "description": "None"}, "id": "call_123", "type": "function"}]',
    }

    for key in expected_present:
        assert key in span_data, f"{key} should have been collected"
        assert span_data[key] == expected_values[key]

    for key in expected_absent:
        assert key not in span_data, f"{key} should not have been collected"

    # This response carries only tool calls, so there is never any response text
    assert ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT not in span_data

    assert span_data[ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME] == "chat"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL] == "test-model"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL] == "test-model-123"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS] == "tool_calls"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] == 10
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] == 8
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] == 18


@pytest.mark.httpx_mock(assert_all_requests_were_expected=False)
@pytest.mark.httpx2_mock(assert_all_requests_were_expected=False)
@pytest.mark.parametrize(
    "data_collection,expected_present,expected_absent",
    [
        pytest.param(
            {"gen_ai": {"inputs": True, "outputs": False}},
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS,
            ],
            id="gen-ai-inputs-enabled-outputs-disabled",
        ),
        pytest.param(
            {"gen_ai": {"inputs": False, "outputs": True}},
            [
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT,
                ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS,
            ],
            [
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES,
                ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS,
            ],
            id="gen-ai-outputs-enabled-inputs-disabled",
        ),
    ],
)
def test_chat_completion_streaming_data_collection_tools(
    sentry_init: "Any",
    capture_items: "Any",
    mock_hf_chat_completion_api_streaming_tools: "Any",
    data_collection: "Any",
    expected_present: "Any",
    expected_absent: "Any",
) -> None:
    sentry_init_kwargs = dict(
        traces_sample_rate=1.0,
        integrations=[HuggingfaceHubIntegration()],
    )
    if data_collection is not None:
        sentry_init_kwargs["data_collection"] = data_collection

    sentry_init(**sentry_init_kwargs)

    client = InferenceClient(model="test-model", provider="hf-inference")

    captured = capture_items("span")

    for _ in client.chat_completion(  # type: ignore[call-overload]
        messages=[{"role": "user", "content": "What is the weather in Paris?"}],
        tools=DATA_COLLECTION_TOOLS,
        tool_choice="auto",
        stream=True,
    ):
        pass
    sentry_sdk.flush()
    spans = [item.payload for item in captured]
    (span,) = [
        sp
        for sp in spans
        if sp["attributes"][ATTRIBUTE_NAMES.SENTRY_OP].startswith("gen_ai")
    ]
    span_data = span["attributes"]

    expected_values = {
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_AVAILABLE_TOOLS: '[{"type": "function", "function": {"name": "get_weather", "description": "Get current weather", "parameters": {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}}}]',
        ATTRIBUTE_NAMES.GEN_AI_REQUEST_MESSAGES: '[{"role": "user", "content": "What is the weather in Paris?"}]',
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TOOL_CALLS: '[{"function": {"arguments": {"location": "Paris"}, "name": "get_weather"}, "id": "call_123", "type": "function", "index": "None"}]',
        ATTRIBUTE_NAMES.GEN_AI_RESPONSE_TEXT: "response with tool calls follows",
    }

    for key in expected_present:
        assert key in span_data, f"{key} should have been collected"
        assert span_data[key] == expected_values[key]

    for key in expected_absent:
        assert key not in span_data, f"{key} should not have been collected"

    assert span_data[ATTRIBUTE_NAMES.GEN_AI_OPERATION_NAME] == "chat"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_REQUEST_MODEL] == "test-model"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_MODEL] == "test-model-123"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_FINISH_REASONS] == "tool_calls"
    assert span_data[ATTRIBUTE_NAMES.GEN_AI_RESPONSE_STREAMING] is True

    if HF_VERSION and HF_VERSION >= (0, 26, 0):
        assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS] == 183
        assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS] == 14
        assert span_data[ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS] == 197
