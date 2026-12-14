from typing import TYPE_CHECKING

import pytest

try:
    import openai
except ImportError:
    openai = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def streaming_chat_completions_model_response():
    def inner(
        usage: "openai.types.CompletionUsage",
        message_contents: "Iterator[str]",
    ):
        return [
            openai.types.chat.ChatCompletionChunk(
                id="chatcmpl-test",
                object="chat.completion.chunk",
                created=10000000,
                model="gpt-3.5-turbo",
                choices=[
                    openai.types.chat.chat_completion_chunk.Choice(
                        index=0,
                        delta=openai.types.chat.chat_completion_chunk.ChoiceDelta(
                            role="assistant"
                        ),
                        finish_reason=None,
                    ),
                ],
            ),
            *[
                openai.types.chat.ChatCompletionChunk(
                    id="chatcmpl-test",
                    object="chat.completion.chunk",
                    created=10000000,
                    model="gpt-3.5-turbo",
                    choices=[
                        openai.types.chat.chat_completion_chunk.Choice(
                            index=0,
                            delta=openai.types.chat.chat_completion_chunk.ChoiceDelta(
                                content=message_content
                            ),
                            finish_reason=None,
                        ),
                    ],
                )
                for message_content in message_contents
            ],
            openai.types.chat.ChatCompletionChunk(
                id="chatcmpl-test",
                object="chat.completion.chunk",
                created=10000000,
                model="gpt-3.5-turbo",
                choices=[
                    openai.types.chat.chat_completion_chunk.Choice(
                        index=0,
                        delta=openai.types.chat.chat_completion_chunk.ChoiceDelta(),
                        finish_reason="stop",
                    ),
                ],
                usage=usage,
            ),
        ]

    return inner


@pytest.fixture
def nonstreaming_chat_completions_model_response():
    def inner(
        response_id: str,
        response_model: str,
        message_content: str,
        created: int,
        usage: "openai.types.CompletionUsage",
    ):
        return openai.types.chat.ChatCompletion(
            id=response_id,
            choices=[
                openai.types.chat.chat_completion.Choice(
                    index=0,
                    finish_reason="stop",
                    message=openai.types.chat.ChatCompletionMessage(
                        role="assistant", content=message_content
                    ),
                )
            ],
            created=created,
            model=response_model,
            object="chat.completion",
            usage=usage,
        )

    return inner


@pytest.fixture
def openai_embedding_model_response():
    return openai.types.CreateEmbeddingResponse(
        data=[
            openai.types.Embedding(
                embedding=[0.1, 0.2, 0.3],
                index=0,
                object="embedding",
            )
        ],
        model="text-embedding-ada-002",
        object="list",
        usage=openai.types.create_embedding_response.Usage(
            prompt_tokens=5,
            total_tokens=5,
        ),
    )


@pytest.fixture
def nonstreaming_responses_model_response():
    def inner(
        message_contents: "Iterator[str]",
        usage: "openai.types.responses.ResponseUsage",
    ):
        return openai.types.responses.Response(
            id="resp_123",
            output=[
                openai.types.responses.ResponseOutputMessage(
                    id="msg_123",
                    type="message",
                    status="completed",
                    content=[
                        openai.types.responses.ResponseOutputText(
                            text=message_content,
                            type="output_text",
                            annotations=[],
                        )
                    ],
                    role="assistant",
                )
                for message_content in message_contents
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model="gpt-4",
            object="response",
            usage=usage,
        )

    return inner


@pytest.fixture
def nonstreaming_responses_tool_call_model_responses():
    def inner(
        tool_name: str,
        arguments: str,
        response_model: str,
        response_text: str,
        response_ids: "Iterator[str]",
        usages: "Iterator[openai.types.responses.ResponseUsage]",
    ):
        yield openai.types.responses.Response(
            id=next(response_ids),
            output=[
                openai.types.responses.ResponseFunctionToolCall(
                    id="call_123",
                    call_id="call_123",
                    name=tool_name,
                    type="function_call",
                    arguments=arguments,
                )
            ],
            parallel_tool_calls=False,
            tool_choice="none",
            tools=[],
            created_at=10000000,
            model=response_model,
            object="response",
            usage=next(usages),
        )

        yield openai.types.responses.Response(
            id=next(response_ids),
            output=[
                openai.types.responses.ResponseOutputMessage(
                    id="msg_final",
                    type="message",
                    status="completed",
                    content=[
                        openai.types.responses.ResponseOutputText(
                            text=response_text,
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
            model=response_model,
            object="response",
            usage=next(usages),
        )

    return inner


@pytest.fixture
def streaming_responses_tool_call_model_responses():
    def inner(
        tool_name: str,
        arguments: str,
        response_model: str,
        response_text: str,
        response_ids: "Iterator[str]",
        usages: "Iterator[openai.types.responses.ResponseUsage]",
    ):
        first_id = next(response_ids)
        second_id = next(response_ids)
        first_usage = next(usages)
        second_usage = next(usages)

        yield [
            openai.types.responses.ResponseCreatedEvent(
                response=openai.types.responses.Response(
                    id=first_id,
                    output=[
                        openai.types.responses.ResponseFunctionToolCall(
                            id="call_123",
                            call_id="call_123",
                            name=tool_name,
                            type="function_call",
                            arguments=arguments,
                        )
                    ],
                    parallel_tool_calls=False,
                    tool_choice="none",
                    tools=[],
                    created_at=10000000,
                    model=response_model,
                    object="response",
                    usage=first_usage,
                ),
                sequence_number=0,
                type="response.created",
            ),
            openai.types.responses.ResponseCompletedEvent(
                response=openai.types.responses.Response(
                    id=first_id,
                    output=[
                        openai.types.responses.ResponseFunctionToolCall(
                            id="call_123",
                            call_id="call_123",
                            name=tool_name,
                            type="function_call",
                            arguments=arguments,
                        )
                    ],
                    parallel_tool_calls=False,
                    tool_choice="none",
                    tools=[],
                    created_at=10000000,
                    model=response_model,
                    object="response",
                    usage=first_usage,
                ),
                sequence_number=5,
                type="response.completed",
            ),
        ]

        yield [
            openai.types.responses.ResponseCreatedEvent(
                response=openai.types.responses.Response(
                    id=second_id,
                    output=[
                        openai.types.responses.ResponseOutputMessage(
                            id="msg_final",
                            type="message",
                            status="in_progress",
                            content=[],
                            role="assistant",
                        )
                    ],
                    parallel_tool_calls=False,
                    tool_choice="none",
                    tools=[],
                    created_at=10000000,
                    model=response_model,
                    object="response",
                    usage=second_usage,
                ),
                sequence_number=0,
                type="response.created",
            ),
            openai.types.responses.ResponseCompletedEvent(
                response=openai.types.responses.Response(
                    id=second_id,
                    output=[
                        openai.types.responses.ResponseOutputMessage(
                            id="msg_final",
                            type="message",
                            status="completed",
                            content=[
                                openai.types.responses.ResponseOutputText(
                                    text=response_text,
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
                    model=response_model,
                    object="response",
                    usage=second_usage,
                ),
                sequence_number=7,
                type="response.completed",
            ),
        ]

    return inner
