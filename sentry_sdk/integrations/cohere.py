import json
import sys
from functools import wraps
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE

from sentry_sdk import consts
from sentry_sdk.ai.utils import set_data_normalized
from sentry_sdk.traces import Span, SpanStatus

if TYPE_CHECKING:
    from typing import Any, Callable, Iterator, Optional

    from sentry_conventions._schemas.shared.gen_ai_chat_message import ChatMessage
    from sentry_conventions._schemas.shared.gen_ai_parts import TextPart


import sentry_sdk
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.tracing_utils import _get_value
from sentry_sdk.utils import (
    capture_internal_exceptions,
    event_from_exception,
    parse_version,
    reraise,
)

try:
    from cohere import (
        ChatStreamEndEvent,
        NonStreamedChatResponse,
    )
    from cohere import (
        __version__ as COHERE_VERSION,
    )
    from cohere.base_client import BaseCohere
    from cohere.client import Client

    if TYPE_CHECKING:
        from cohere import StreamedChatResponse
except ImportError:
    raise DidNotEnable("Cohere not installed or incompatible")

try:
    # cohere 5.9.3+
    from cohere import StreamEndStreamedChatResponse
except ImportError:
    from cohere import StreamedChatResponse_StreamEnd as StreamEndStreamedChatResponse

try:
    from cohere.v2.client import V2Client
except ImportError:
    V2Client = None


COLLECTED_CHAT_PARAMS = {
    "model": ATTRIBUTE._AI_MODEL_ID,
    "k": ATTRIBUTE.AI_TOP_K,
    "p": ATTRIBUTE.AI_TOP_P,
    "seed": ATTRIBUTE.AI_SEED,
    "frequency_penalty": ATTRIBUTE.AI_FREQUENCY_PENALTY,
    "presence_penalty": ATTRIBUTE.AI_PRESENCE_PENALTY,
    "raw_prompting": ATTRIBUTE.AI_RAW_PROMPTING,
}

COLLECTED_PII_CHAT_PARAMS = {
    "tools": ATTRIBUTE.AI_TOOLS,
    "preamble": ATTRIBUTE.AI_PREAMBLE,
}

COLLECTED_CHAT_RESP_ATTRS = {
    "generation_id": ATTRIBUTE.AI_GENERATION_ID,
    "is_search_required": ATTRIBUTE.AI_IS_SEARCH_REQUIRED,
    "finish_reason": ATTRIBUTE.AI_FINISH_REASON,
}

COLLECTED_PII_CHAT_RESP_ATTRS = {
    "citations": ATTRIBUTE.AI_CITATIONS,
    "documents": ATTRIBUTE.AI_DOCUMENTS,
    "search_queries": ATTRIBUTE.AI_SEARCH_QUERIES,
    "search_results": ATTRIBUTE.AI_SEARCH_RESULTS,
    "tool_calls": ATTRIBUTE.AI_TOOL_CALLS,
}

_REQUEST_PARAMS = {
    "model": ATTRIBUTE.GEN_AI_REQUEST_MODEL,
    "max_tokens": ATTRIBUTE.GEN_AI_REQUEST_MAX_TOKENS,
    "temperature": ATTRIBUTE.GEN_AI_REQUEST_TEMPERATURE,
    "seed": ATTRIBUTE.GEN_AI_REQUEST_SEED,
    "frequency_penalty": ATTRIBUTE.GEN_AI_REQUEST_FREQUENCY_PENALTY,
    "presence_penalty": ATTRIBUTE.GEN_AI_REQUEST_PRESENCE_PENALTY,
    "k": ATTRIBUTE.GEN_AI_REQUEST_TOP_K,
    "p": ATTRIBUTE.GEN_AI_REQUEST_TOP_P,
}


class CohereIntegration(Integration):
    identifier = "cohere"
    origin = f"auto.ai.{identifier}"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(COHERE_VERSION)
        _check_minimum_version(CohereIntegration, version)

        BaseCohere.chat = _wrap_chat(BaseCohere.chat, streaming=False)
        Client.embed = _wrap_embed(Client.embed)
        BaseCohere.chat_stream = _wrap_chat(BaseCohere.chat_stream, streaming=True)

        if V2Client is not None:
            V2Client.chat = _wrap_chat_v2(V2Client.chat, streaming=False)
            V2Client.chat_stream = _wrap_chat_v2(V2Client.chat_stream, streaming=True)
            if hasattr(V2Client, "embed"):
                V2Client.embed = _wrap_embed_v2(V2Client.embed)


def _capture_exception(exc: "Any") -> None:
    event, hint = event_from_exception(
        exc,
        mechanism={"type": "cohere", "handled": False},
    )
    sentry_sdk.capture_event(event, hint=hint)


def _wrap_chat(f: "Callable[..., Any]", streaming: bool) -> "Callable[..., Any]":
    def collect_chat_response_fields(
        span: "Span",
        res: "NonStreamedChatResponse",
        include_pii: bool,
    ) -> None:
        if include_pii:
            if hasattr(res, "text"):
                set_data_normalized(
                    span,
                    ATTRIBUTE.AI_RESPONSES,
                    [res.text],
                )
            for pii_attr, key in COLLECTED_PII_CHAT_RESP_ATTRS.items():
                if hasattr(res, pii_attr):
                    set_data_normalized(span, key, getattr(res, pii_attr))

        for attr, key in COLLECTED_CHAT_RESP_ATTRS.items():
            if hasattr(res, attr):
                set_data_normalized(span, key, getattr(res, attr))

        if hasattr(res, "meta"):
            if hasattr(res.meta, "billed_units"):
                if res.meta.billed_units.input_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )

                if res.meta.billed_units.output_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS,
                        res.meta.billed_units.output_tokens,
                    )

                if (
                    res.meta.billed_units.input_tokens is not None
                    and res.meta.billed_units.output_tokens is not None
                ):
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.billed_units.input_tokens
                        + res.meta.billed_units.output_tokens,
                    )
            elif hasattr(res.meta, "tokens"):
                if res.meta.tokens.input_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.tokens.input_tokens,
                    )

                if res.meta.tokens.output_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS,
                        res.meta.tokens.output_tokens,
                    )

                if (
                    res.meta.tokens.input_tokens is not None
                    and res.meta.tokens.output_tokens is not None
                ):
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.tokens.input_tokens + res.meta.tokens.output_tokens,
                    )

            if hasattr(res.meta, "warnings"):
                set_data_normalized(span, ATTRIBUTE.AI_WARNINGS, res.meta.warnings)

    @wraps(f)
    def new_chat(*args: "Any", **kwargs: "Any") -> "Any":
        integration = sentry_sdk.get_client().get_integration(CohereIntegration)

        if (
            integration is None
            or "message" not in kwargs
            or not isinstance(kwargs.get("message"), str)
        ):
            return f(*args, **kwargs)

        message = kwargs.get("message")

        span = sentry_sdk.start_span(
            name="cohere.client.Chat",
            attributes={
                ATTRIBUTE.SENTRY_OP: consts.OP.GEN_AI_CHAT,
                ATTRIBUTE.GEN_AI_OPERATION_NAME: "chat",
                ATTRIBUTE.SENTRY_ORIGIN: CohereIntegration.origin,
            },
        )

        try:
            res = f(*args, **kwargs)
        except Exception as e:
            exc_info = sys.exc_info()
            with capture_internal_exceptions():
                _capture_exception(e)
                span.__exit__(*exc_info)

            reraise(*exc_info)

        with capture_internal_exceptions():
            if sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]:
                set_data_normalized(
                    span,
                    ATTRIBUTE.AI_INPUT_MESSAGES,
                    list(
                        map(
                            lambda x: {
                                "role": getattr(x, "role", "").lower(),
                                "content": getattr(x, "message", ""),
                            },
                            kwargs.get("chat_history", []),
                        )
                    )
                    + [{"role": "user", "content": message}],
                )
                for k, v in COLLECTED_PII_CHAT_PARAMS.items():
                    if k in kwargs:
                        set_data_normalized(span, v, kwargs[k])

            for k, v in COLLECTED_CHAT_PARAMS.items():
                if k in kwargs:
                    set_data_normalized(span, v, kwargs[k])
            set_data_normalized(span, ATTRIBUTE.AI_STREAMING, False)

            if streaming:
                old_iterator = res

                def new_iterator() -> "Iterator[StreamedChatResponse]":
                    try:
                        for x in old_iterator:
                            with capture_internal_exceptions():
                                if isinstance(x, ChatStreamEndEvent) or isinstance(
                                    x, StreamEndStreamedChatResponse
                                ):
                                    collect_chat_response_fields(
                                        span,
                                        x.response,
                                        include_pii=sentry_sdk.get_client().options[
                                            "data_collection"
                                        ]["gen_ai"]["outputs"],
                                    )
                            yield x
                    except Exception:
                        exc_info = sys.exc_info()
                        with capture_internal_exceptions():
                            span.__exit__(*exc_info)
                        reraise(*exc_info)

                    span.end()

                return new_iterator()
            elif isinstance(res, NonStreamedChatResponse):
                collect_chat_response_fields(
                    span,
                    res,
                    include_pii=sentry_sdk.get_client().options["data_collection"][
                        "gen_ai"
                    ]["outputs"],
                )
                span.end()
            else:
                set_data_normalized(span, "unknown_response", True)
                span.end()
        return res

    return new_chat


def _wrap_embed(f: "Callable[..., Any]") -> "Callable[..., Any]":
    @wraps(f)
    def new_embed(*args: "Any", **kwargs: "Any") -> "Any":
        integration = sentry_sdk.get_client().get_integration(CohereIntegration)
        if integration is None:
            return f(*args, **kwargs)

        with sentry_sdk.start_span(
            name="Cohere Embedding Creation",
            attributes={
                ATTRIBUTE.SENTRY_OP: consts.OP.GEN_AI_EMBEDDINGS,
                ATTRIBUTE.GEN_AI_OPERATION_NAME: "embeddings",
                ATTRIBUTE.SENTRY_ORIGIN: CohereIntegration.origin,
            },
        ) as span:
            if (
                "texts" in kwargs
                and sentry_sdk.get_client().options["data_collection"]["gen_ai"][
                    "inputs"
                ]
            ):
                if isinstance(kwargs["texts"], str):
                    set_data_normalized(span, ATTRIBUTE.AI_TEXTS, [kwargs["texts"]])
                elif (
                    isinstance(kwargs["texts"], list)
                    and len(kwargs["texts"]) > 0
                    and isinstance(kwargs["texts"][0], str)
                ):
                    set_data_normalized(
                        span, ATTRIBUTE.AI_INPUT_MESSAGES, kwargs["texts"]
                    )

            if "model" in kwargs:
                set_data_normalized(span, ATTRIBUTE._AI_MODEL_ID, kwargs["model"])
            try:
                res = f(*args, **kwargs)
            except Exception as e:
                exc_info = sys.exc_info()
                with capture_internal_exceptions():
                    _capture_exception(e)
                reraise(*exc_info)
            if (
                hasattr(res, "meta")
                and hasattr(res.meta, "billed_units")
                and hasattr(res.meta.billed_units, "input_tokens")
            ):
                if res.meta.billed_units.input_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )

                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )
            return res

    return new_embed


def _text_parts(content: "Any") -> "list[TextPart]":
    if isinstance(content, str):
        return [{"type": "text", "content": content}] if content else []

    parts: "list[TextPart]" = []
    for block in content or []:
        text = _get_value(block, "text")
        if _get_value(block, "type") == "text" and isinstance(text, str):
            parts.append({"type": "text", "content": text})
    return parts


def _start_chat_span(kwargs: "dict[str, Any]", streaming: bool) -> "Span":
    model = kwargs.get("model")
    span = sentry_sdk.start_span(
        name=f"chat {model}" if model is not None else "chat",
        attributes={
            ATTRIBUTE.SENTRY_OP: consts.OP.GEN_AI_CHAT,
            ATTRIBUTE.SENTRY_ORIGIN: CohereIntegration.origin,
            ATTRIBUTE.GEN_AI_PROVIDER_NAME: "cohere",
            ATTRIBUTE.GEN_AI_OPERATION_NAME: "chat",
            ATTRIBUTE.GEN_AI_RESPONSE_STREAMING: streaming,
        },
    )

    with capture_internal_exceptions():
        for kwarg, attribute in _REQUEST_PARAMS.items():
            value = kwargs.get(kwarg)
            if value is not None:
                span.set_attribute(attribute, value)

        input_messages = kwargs.get("messages")
        if (
            isinstance(input_messages, (list, tuple))
            and sentry_sdk.get_client().options["data_collection"]["gen_ai"]["inputs"]
        ):
            system_instructions: "list[TextPart]" = []
            messages: "list[ChatMessage]" = []
            for message in input_messages:
                role = _get_value(message, "role")
                parts = _text_parts(_get_value(message, "content"))
                if role == "system":
                    system_instructions.extend(parts)
                elif isinstance(role, str):
                    messages.append({"role": role, "parts": [*parts]})
            if system_instructions:
                span.set_attribute(
                    ATTRIBUTE.GEN_AI_SYSTEM_INSTRUCTIONS,
                    json.dumps(system_instructions),
                )
            span.set_attribute(ATTRIBUTE.GEN_AI_INPUT_MESSAGES, json.dumps(messages))

    return span


def _set_response_data(
    span: "Span",
    usage: "Any",
    response_id: "Optional[str]" = None,
    finish_reason: "Optional[str]" = None,
    content: "Any" = None,
) -> None:
    if response_id is not None:
        span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_ID, response_id)
    if finish_reason is not None:
        span.set_attribute(ATTRIBUTE.GEN_AI_RESPONSE_FINISH_REASONS, finish_reason)

    tokens = _get_value(usage, "billed_units") or _get_value(usage, "tokens")
    input_tokens = _get_value(tokens, "input_tokens")
    if input_tokens is not None:
        span.set_attribute(ATTRIBUTE.GEN_AI_USAGE_INPUT_TOKENS, int(input_tokens))
    output_tokens = _get_value(tokens, "output_tokens")
    if output_tokens is not None:
        span.set_attribute(ATTRIBUTE.GEN_AI_USAGE_OUTPUT_TOKENS, int(output_tokens))

    parts = _text_parts(content)
    if (
        parts
        and sentry_sdk.get_client().options["data_collection"]["gen_ai"]["outputs"]
    ):
        message: "ChatMessage" = {"role": "assistant", "parts": [*parts]}
        span.set_attribute(ATTRIBUTE.GEN_AI_OUTPUT_MESSAGES, json.dumps([message]))


def _wrap_chat_v2(f: "Callable[..., Any]", streaming: bool) -> "Callable[..., Any]":
    @wraps(f)
    def new_chat(*args: "Any", **kwargs: "Any") -> "Any":
        if (
            sentry_sdk.get_client().get_integration(CohereIntegration) is None
            or sentry_sdk.get_current_scope()._agent_framework_chat_generation_entered
        ):
            return f(*args, **kwargs)

        if streaming:
            return _iterate_v2_stream(f(*args, **kwargs), kwargs)

        with _start_chat_span(kwargs, streaming=False) as span:
            try:
                res = f(*args, **kwargs)
            except Exception as e:
                with capture_internal_exceptions():
                    _capture_exception(e)
                raise

            with capture_internal_exceptions():
                _set_response_data(
                    span, res.usage, res.id, res.finish_reason, res.message.content
                )
            return res

    return new_chat


def _iterate_v2_stream(
    stream: "Iterator[Any]", kwargs: "dict[str, Any]"
) -> "Iterator[Any]":
    span = _start_chat_span(kwargs, streaming=True)
    usage = response_id = finish_reason = None
    text = ""

    try:
        for event in stream:
            with capture_internal_exceptions():
                if event.type == "message-start":
                    response_id = event.id
                elif event.type == "content-delta":
                    text += event.delta.message.content.text or ""
                elif event.type == "message-end":
                    finish_reason = event.delta.finish_reason
                    usage = event.delta.usage
            yield event
    except Exception as e:
        with capture_internal_exceptions():
            _capture_exception(e)
        span.status = SpanStatus.ERROR
        raise
    finally:
        with capture_internal_exceptions():
            _set_response_data(span, usage, response_id, finish_reason, text)
        span.end()


def _wrap_embed_v2(f: "Callable[..., Any]") -> "Callable[..., Any]":
    @wraps(f)
    def new_embed(*args: "Any", **kwargs: "Any") -> "Any":
        if sentry_sdk.get_client().get_integration(CohereIntegration) is None:
            return f(*args, **kwargs)

        model = kwargs.get("model")
        with sentry_sdk.start_span(
            name=f"embeddings {model}" if model is not None else "embeddings",
            attributes={
                ATTRIBUTE.SENTRY_OP: consts.OP.GEN_AI_EMBEDDINGS,
                ATTRIBUTE.SENTRY_ORIGIN: CohereIntegration.origin,
                ATTRIBUTE.GEN_AI_PROVIDER_NAME: "cohere",
                ATTRIBUTE.GEN_AI_OPERATION_NAME: "embeddings",
            },
        ) as span:
            with capture_internal_exceptions():
                if model is not None:
                    span.set_attribute(ATTRIBUTE.GEN_AI_REQUEST_MODEL, model)
                texts = kwargs.get("texts")
                if (
                    texts
                    and sentry_sdk.get_client().options["data_collection"]["gen_ai"][
                        "inputs"
                    ]
                ):
                    span.set_attribute(
                        ATTRIBUTE.GEN_AI_EMBEDDINGS_INPUT, json.dumps(texts)
                    )

            try:
                res = f(*args, **kwargs)
            except Exception as e:
                with capture_internal_exceptions():
                    _capture_exception(e)
                raise

            with capture_internal_exceptions():
                _set_response_data(span, res.meta)
            return res

    return new_embed
