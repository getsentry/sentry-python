import json
from unittest import mock  # python 3.3 and above

import httpx
import pytest
from cohere import ChatMessage, Client
from httpx import Client as HTTPXClient
from sentry_conventions.attributes import ATTRIBUTE

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.cohere import CohereIntegration

try:
    from cohere import ClientV2
except ImportError:
    ClientV2 = None

requires_v2 = pytest.mark.skipif(
    ClientV2 is None, reason="This version of Cohere has no ClientV2"
)


def test_nonstreaming_chat(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "text": "the model response",
                "meta": {
                    "billed_units": {
                        "output_tokens": 10,
                        "input_tokens": 20,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    response = client.chat(
        model="some-model",
        chat_history=[ChatMessage(role="SYSTEM", message="some context")],
        message="hello",
    ).text

    assert response == "the model response"
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert span["attributes"][ATTRIBUTE._AI_MODEL_ID] == "some-model"

    assert (
        '{"role": "system", "content": "some context"}'
        in span["attributes"][ATTRIBUTE.AI_INPUT_MESSAGES]
    )
    assert (
        '{"role": "user", "content": "hello"}'
        in span["attributes"][ATTRIBUTE.AI_INPUT_MESSAGES]
    )
    assert "the model response" in span["attributes"][ATTRIBUTE.AI_RESPONSES]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 30


def test_nonstreaming_chat_no_sensitive_data(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "text": "the model response",
                "meta": {
                    "billed_units": {
                        "output_tokens": 10,
                        "input_tokens": 20,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    response = client.chat(
        model="some-model",
        chat_history=[ChatMessage(role="SYSTEM", message="some context")],
        message="hello",
    ).text

    assert response == "the model response"
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert span["attributes"][ATTRIBUTE._AI_MODEL_ID] == "some-model"

    assert ATTRIBUTE.AI_INPUT_MESSAGES not in span["attributes"]
    assert ATTRIBUTE.AI_RESPONSES not in span["attributes"]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 30


def test_streaming_chat(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.send = mock.Mock(
        return_value=httpx.Response(
            200,
            content="\n".join(
                [
                    json.dumps({"event_type": "text-generation", "text": "the model "}),
                    json.dumps({"event_type": "text-generation", "text": "response"}),
                    json.dumps(
                        {
                            "event_type": "stream-end",
                            "finish_reason": "COMPLETE",
                            "response": {
                                "text": "the model response",
                                "meta": {
                                    "billed_units": {
                                        "output_tokens": 10,
                                        "input_tokens": 20,
                                    }
                                },
                            },
                        }
                    ),
                ]
            ),
        )
    )
    items = capture_items("span")

    responses = list(
        client.chat_stream(
            model="some-model",
            chat_history=[ChatMessage(role="SYSTEM", message="some context")],
            message="hello",
        )
    )
    response_string = responses[-1].response.text

    assert response_string == "the model response"
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert span["attributes"][ATTRIBUTE._AI_MODEL_ID] == "some-model"

    assert (
        '{"role": "system", "content": "some context"}'
        in span["attributes"][ATTRIBUTE.AI_INPUT_MESSAGES]
    )
    assert (
        '{"role": "user", "content": "hello"}'
        in span["attributes"][ATTRIBUTE.AI_INPUT_MESSAGES]
    )
    assert "the model response" in span["attributes"][ATTRIBUTE.AI_RESPONSES]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 30


def test_streaming_chat_no_sensitive_data(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.send = mock.Mock(
        return_value=httpx.Response(
            200,
            content="\n".join(
                [
                    json.dumps({"event_type": "text-generation", "text": "the model "}),
                    json.dumps({"event_type": "text-generation", "text": "response"}),
                    json.dumps(
                        {
                            "event_type": "stream-end",
                            "finish_reason": "COMPLETE",
                            "response": {
                                "text": "the model response",
                                "meta": {
                                    "billed_units": {
                                        "output_tokens": 10,
                                        "input_tokens": 20,
                                    }
                                },
                            },
                        }
                    ),
                ]
            ),
        )
    )
    items = capture_items("span")

    responses = list(
        client.chat_stream(
            model="some-model",
            chat_history=[ChatMessage(role="SYSTEM", message="some context")],
            message="hello",
        )
    )
    response_string = responses[-1].response.text

    assert response_string == "the model response"
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert span["attributes"][ATTRIBUTE._AI_MODEL_ID] == "some-model"

    assert ATTRIBUTE.AI_INPUT_MESSAGES not in span["attributes"]
    assert ATTRIBUTE.AI_RESPONSES not in span["attributes"]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 30


def test_embed(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": True,
                "outputs": True,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "response_type": "embeddings_floats",
                "id": "1",
                "texts": ["hello"],
                "embeddings": [[1.0, 2.0, 3.0]],
                "meta": {
                    "billed_units": {
                        "input_tokens": 10,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    response = client.embed(texts=["hello"], model="text-embedding-3-large")

    assert len(response.embeddings[0]) == 3
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_EMBEDDINGS
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "embeddings"
    assert "hello" in span["attributes"][ATTRIBUTE.AI_INPUT_MESSAGES]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 10


def test_embed_no_sensitive_data(
    sentry_init,
    capture_items,
):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={
            "gen_ai": {
                "inputs": False,
                "outputs": False,
            }
        },
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "response_type": "embeddings_floats",
                "id": "1",
                "texts": ["hello"],
                "embeddings": [[1.0, 2.0, 3.0]],
                "meta": {
                    "billed_units": {
                        "input_tokens": 10,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    response = client.embed(texts=["hello"], model="text-embedding-3-large")

    assert len(response.embeddings[0]) == 3
    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload

    assert span["attributes"][ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_EMBEDDINGS
    assert span["attributes"][ATTRIBUTE.GEN_AI_OPERATION_NAME] == "embeddings"
    assert ATTRIBUTE.AI_INPUT_MESSAGES not in span["attributes"]

    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10
    assert span["attributes"][ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS] == 10


def test_bad_chat(sentry_init, capture_items):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("event", "span")

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        side_effect=httpx.HTTPError("API rate limit reached")
    )
    with pytest.raises(httpx.HTTPError):
        client.chat(model="some-model", message="hello")

    (event,) = (item.payload for item in items if item.type == "event")
    assert event["level"] == "error"

    sentry_sdk.flush()
    (span,) = (item.payload for item in items if item.type == "span")
    assert span["status"] == "error"


def test_span_status_error(sentry_init, capture_items):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("span")

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        side_effect=httpx.HTTPError("API rate limit reached")
    )
    with pytest.raises(httpx.HTTPError):
        client.chat(model="some-model", message="hello")

    sentry_sdk.flush()

    assert len(items) == 1
    span = items[0].payload
    assert span["status"] == "error"


def test_span_origin_chat(sentry_init, capture_items):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "text": "the model response",
                "meta": {
                    "billed_units": {
                        "output_tokens": 10,
                        "input_tokens": 20,
                    }
                },
            },
        )
    )

    client.chat(
        model="some-model",
        chat_history=[ChatMessage(role="SYSTEM", message="some context")],
        message="hello",
    ).text

    sentry_sdk.flush()
    (span,) = (item.payload for item in items)
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.cohere"


def test_span_origin_embed(sentry_init, capture_items):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )

    items = capture_items("span")

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "response_type": "embeddings_floats",
                "id": "1",
                "texts": ["hello"],
                "embeddings": [[1.0, 2.0, 3.0]],
                "meta": {
                    "billed_units": {
                        "input_tokens": 10,
                    }
                },
            },
        )
    )

    client.embed(texts=["hello"], model="text-embedding-3-large")

    sentry_sdk.flush()
    (span,) = (item.payload for item in items)
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.cohere"


# data_collection config, expect_inputs, expect_outputs
DATA_COLLECTION_CASES = [
    pytest.param(
        {"gen_ai": {"inputs": True, "outputs": False}},
        True,
        False,
        id="gen-ai-inputs-enabled-outputs-disabled",
    ),
    pytest.param(
        {"gen_ai": {"inputs": False, "outputs": True}},
        False,
        True,
        id="gen-ai-outputs-enabled-inputs-disabled",
    ),
]


def _init_with_data_collection(
    sentry_init,
    data_collection,
):
    kwargs = dict(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )
    if data_collection is not None:
        kwargs["data_collection"] = data_collection

    sentry_init(**kwargs)


@pytest.mark.parametrize(
    "data_collection, expect_inputs, expect_outputs",
    DATA_COLLECTION_CASES,
)
def test_nonstreaming_chat_data_collection(
    sentry_init,
    capture_items,
    data_collection,
    expect_inputs,
    expect_outputs,
):
    _init_with_data_collection(
        sentry_init,
        data_collection,
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "text": "the model response",
                "generation_id": "gen-1",
                "citations": [
                    {
                        "start": 0,
                        "end": 3,
                        "text": "the",
                        "document_ids": ["doc-1"],
                    }
                ],
                "meta": {
                    "billed_units": {
                        "output_tokens": 10,
                        "input_tokens": 20,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    client.chat(
        model="some-model",
        chat_history=[ChatMessage(role="SYSTEM", message="some context")],
        message="hello",
        preamble="be concise",
    )
    sentry_sdk.flush()
    assert len(items) == 1
    attributes = items[0].payload["attributes"]

    assert attributes[ATTRIBUTE._AI_MODEL_ID] == "some-model"
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10
    assert attributes[ATTRIBUTE.AI_GENERATION_ID] == "gen-1"

    if expect_inputs:
        assert '{"role": "user", "content": "hello"}' in str(
            attributes[ATTRIBUTE.AI_INPUT_MESSAGES]
        )
        assert attributes[ATTRIBUTE.AI_PREAMBLE] == "be concise"
    else:
        assert ATTRIBUTE.AI_INPUT_MESSAGES not in attributes
        assert ATTRIBUTE.AI_PREAMBLE not in attributes

    if expect_outputs:
        assert "the model response" in str(attributes[ATTRIBUTE.AI_RESPONSES])
        assert "doc-1" in str(attributes[ATTRIBUTE.AI_CITATIONS])
    else:
        assert ATTRIBUTE.AI_RESPONSES not in attributes
        assert ATTRIBUTE.AI_CITATIONS not in attributes


@pytest.mark.parametrize(
    "data_collection, expect_inputs, expect_outputs",
    DATA_COLLECTION_CASES,
)
def test_streaming_chat_data_collection(
    sentry_init,
    capture_items,
    data_collection,
    expect_inputs,
    expect_outputs,
):
    _init_with_data_collection(
        sentry_init,
        data_collection,
    )

    client = Client(api_key="z")
    HTTPXClient.send = mock.Mock(
        return_value=httpx.Response(
            200,
            content="\n".join(
                [
                    json.dumps({"event_type": "text-generation", "text": "the model "}),
                    json.dumps({"event_type": "text-generation", "text": "response"}),
                    json.dumps(
                        {
                            "event_type": "stream-end",
                            "finish_reason": "COMPLETE",
                            "response": {
                                "text": "the model response",
                                "generation_id": "gen-1",
                                "citations": [
                                    {
                                        "start": 0,
                                        "end": 3,
                                        "text": "the",
                                        "document_ids": ["doc-1"],
                                    }
                                ],
                                "meta": {
                                    "billed_units": {
                                        "output_tokens": 10,
                                        "input_tokens": 20,
                                    }
                                },
                            },
                        }
                    ),
                ]
            ),
        )
    )
    items = capture_items("span")

    list(
        client.chat_stream(
            model="some-model",
            chat_history=[ChatMessage(role="SYSTEM", message="some context")],
            message="hello",
            preamble="be concise",
        )
    )
    sentry_sdk.flush()
    assert len(items) == 1
    attributes = items[0].payload["attributes"]

    assert attributes[ATTRIBUTE._AI_MODEL_ID] == "some-model"
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10

    if expect_inputs:
        assert '{"role": "user", "content": "hello"}' in str(
            attributes[ATTRIBUTE.AI_INPUT_MESSAGES]
        )
        assert attributes[ATTRIBUTE.AI_PREAMBLE] == "be concise"
    else:
        assert ATTRIBUTE.AI_INPUT_MESSAGES not in attributes
        assert ATTRIBUTE.AI_PREAMBLE not in attributes

    if expect_outputs:
        assert "the model response" in str(attributes[ATTRIBUTE.AI_RESPONSES])
        assert "doc-1" in str(attributes[ATTRIBUTE.AI_CITATIONS])
    else:
        assert ATTRIBUTE.AI_RESPONSES not in attributes
        assert ATTRIBUTE.AI_CITATIONS not in attributes


@pytest.mark.parametrize(
    "data_collection, expect_inputs, expect_outputs",
    DATA_COLLECTION_CASES,
)
def test_embed_data_collection(
    sentry_init,
    capture_items,
    data_collection,
    expect_inputs,
    expect_outputs,
):
    _init_with_data_collection(
        sentry_init,
        data_collection,
    )

    client = Client(api_key="z")
    HTTPXClient.request = mock.Mock(
        return_value=httpx.Response(
            200,
            json={
                "response_type": "embeddings_floats",
                "id": "1",
                "texts": ["hello"],
                "embeddings": [[1.0, 2.0, 3.0]],
                "meta": {
                    "billed_units": {
                        "input_tokens": 10,
                    }
                },
            },
        )
    )
    items = capture_items("span")

    client.embed(texts=["hello"], model="text-embedding-3-large")
    sentry_sdk.flush()
    assert len(items) == 1
    attributes = items[0].payload["attributes"]

    assert attributes[ATTRIBUTE._AI_MODEL_ID] == "text-embedding-3-large"
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10

    if expect_inputs:
        assert "hello" in str(attributes[ATTRIBUTE.AI_INPUT_MESSAGES])
    else:
        assert ATTRIBUTE.AI_INPUT_MESSAGES not in attributes


@requires_v2
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("inputs, outputs", [(True, False), (False, True)])
def test_chat_v2(sentry_init, capture_items, inputs, outputs, streaming):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": inputs, "outputs": outputs}},
    )
    items = capture_items("span")

    request = {
        "model": "some-model",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hello"},
        ],
        "k": 3,
        "p": 0.8,
    }
    usage = {"billed_units": {"input_tokens": 20, "output_tokens": 10}}
    response = {
        "id": "some-id",
        "message": {"content": [{"type": "text", "text": "Hi there"}]},
        "finish_reason": "COMPLETE",
        "usage": usage,
    }
    events = [
        {"type": "message-start", "id": "some-id"},
        {"type": "content-delta", "delta": {"message": {"content": {"text": "Hi "}}}},
        {"type": "content-delta", "delta": {"message": {"content": {"text": "there"}}}},
        {"type": "message-end", "delta": {"finish_reason": "COMPLETE", "usage": usage}},
    ]

    client = ClientV2(api_key="z")
    if streaming:
        http_response = httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        )
        with mock.patch.object(HTTPXClient, "send", return_value=http_response):
            assert len(list(client.chat_stream(**request))) == len(events)
    else:
        http_response = httpx.Response(200, json=response)
        with mock.patch.object(HTTPXClient, "request", return_value=http_response):
            assert client.chat(**request).id == "some-id"

    sentry_sdk.flush()
    (span,) = (item.payload for item in items)
    attributes = span["attributes"]

    assert span["name"] == "chat some-model"
    assert attributes[ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_CHAT
    assert attributes[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.cohere"
    assert attributes[ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "cohere"
    assert attributes[ATTRIBUTE.GEN_AI_OPERATION_NAME] == "chat"
    assert attributes[ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "some-model"
    assert attributes[ATTRIBUTE.GEN_AI_REQUEST_TOP_K] == 3
    assert attributes[ATTRIBUTE.GEN_AI_REQUEST_TOP_P] == 0.8
    assert attributes[ATTRIBUTE.GEN_AI_RESPONSE_STREAMING] is streaming
    assert attributes[ATTRIBUTE.GEN_AI_RESPONSE_ID] == "some-id"
    assert attributes[ATTRIBUTE.GEN_AI_RESPONSE_FINISH_REASONS] == "COMPLETE"
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 20
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS] == 10

    if inputs:
        assert json.loads(attributes[ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS]) == [
            {"type": "text", "content": "Be brief."}
        ]
        assert json.loads(attributes[ATTRIBUTE.GEN_AI_INPUT_MESSAGES]) == [
            {"role": "user", "parts": [{"type": "text", "content": "Hello"}]}
        ]
    else:
        assert ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS not in attributes
        assert ATTRIBUTE.GEN_AI_INPUT_MESSAGES not in attributes

    if outputs:
        assert json.loads(attributes[ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES]) == [
            {"role": "assistant", "parts": [{"type": "text", "content": "Hi there"}]}
        ]
    else:
        assert ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES not in attributes


@requires_v2
@pytest.mark.parametrize(
    "method, kwargs",
    [
        ("chat", {"messages": [{"role": "user", "content": "Hello"}]}),
        ("chat_stream", {"messages": [{"role": "user", "content": "Hello"}]}),
        ("embed", {"texts": ["Hello"], "input_type": "search_document"}),
    ],
)
def test_bad_call_v2(sentry_init, capture_items, method, kwargs):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
    )
    items = capture_items("event", "span")

    call = getattr(ClientV2(api_key="z"), method)
    fail = mock.Mock(side_effect=httpx.HTTPError("API rate limit reached"))
    with mock.patch.multiple(HTTPXClient, request=fail, send=fail):
        with pytest.raises(httpx.HTTPError):
            list(call(model="some-model", **kwargs))

    (event,) = (item.payload for item in items if item.type == "event")
    assert event["level"] == "error"

    sentry_sdk.flush()
    (span,) = (item.payload for item in items if item.type == "span")
    assert span["status"] == "error"


@requires_v2
@pytest.mark.parametrize("inputs", [True, False])
def test_embed_v2(sentry_init, capture_items, inputs):
    sentry_init(
        integrations=[CohereIntegration()],
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": inputs}},
    )
    items = capture_items("span")

    response = {
        "id": "some-id",
        "embeddings": {"float": [[1.0, 2.0, 3.0]]},
        "meta": {"billed_units": {"input_tokens": 10}},
    }
    http_response = httpx.Response(200, json=response)
    with mock.patch.object(HTTPXClient, "request", return_value=http_response):
        result = ClientV2(api_key="z").embed(
            model="some-model", texts=["Hello"], input_type="search_document"
        )
    assert result.id == "some-id"

    sentry_sdk.flush()
    (span,) = (item.payload for item in items)
    attributes = span["attributes"]

    assert span["name"] == "embeddings some-model"
    assert attributes[ATTRIBUTE.SENTRY_OP] == OP.GEN_AI_EMBEDDINGS
    assert attributes[ATTRIBUTE.SENTRY_ORIGIN] == "auto.ai.cohere"
    assert attributes[ATTRIBUTE.GEN_AI_PROVIDER_NAME] == "cohere"
    assert attributes[ATTRIBUTE.GEN_AI_OPERATION_NAME] == "embeddings"
    assert attributes[ATTRIBUTE.GEN_AI_REQUEST_MODEL] == "some-model"
    assert attributes[ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS] == 10

    if inputs:
        assert attributes[ATTRIBUTE.GEN_AI_EMBEDDINGS_INPUT] == '["Hello"]'
    else:
        assert ATTRIBUTE.GEN_AI_EMBEDDINGS_INPUT not in attributes
