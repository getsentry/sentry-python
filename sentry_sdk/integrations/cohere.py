import sys
from functools import wraps
from typing import TYPE_CHECKING

from sentry_conventions.attributes import ATTRIBUTE_NAMES

from sentry_sdk import consts
from sentry_sdk.ai.utils import set_data_normalized
from sentry_sdk.traces import Span

if TYPE_CHECKING:
    from typing import Any, Callable, Iterator


import sentry_sdk
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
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


COLLECTED_CHAT_PARAMS = {
    "model": ATTRIBUTE_NAMES._AI_MODEL_ID,
    "k": ATTRIBUTE_NAMES.AI_TOP_K,
    "p": ATTRIBUTE_NAMES.AI_TOP_P,
    "seed": ATTRIBUTE_NAMES.AI_SEED,
    "frequency_penalty": ATTRIBUTE_NAMES.AI_FREQUENCY_PENALTY,
    "presence_penalty": ATTRIBUTE_NAMES.AI_PRESENCE_PENALTY,
    "raw_prompting": ATTRIBUTE_NAMES.AI_RAW_PROMPTING,
}

COLLECTED_PII_CHAT_PARAMS = {
    "tools": ATTRIBUTE_NAMES.AI_TOOLS,
    "preamble": ATTRIBUTE_NAMES.AI_PREAMBLE,
}

COLLECTED_CHAT_RESP_ATTRS = {
    "generation_id": ATTRIBUTE_NAMES.AI_GENERATION_ID,
    "is_search_required": ATTRIBUTE_NAMES.AI_IS_SEARCH_REQUIRED,
    "finish_reason": ATTRIBUTE_NAMES.AI_FINISH_REASON,
}

COLLECTED_PII_CHAT_RESP_ATTRS = {
    "citations": ATTRIBUTE_NAMES.AI_CITATIONS,
    "documents": ATTRIBUTE_NAMES.AI_DOCUMENTS,
    "search_queries": ATTRIBUTE_NAMES.AI_SEARCH_QUERIES,
    "search_results": ATTRIBUTE_NAMES.AI_SEARCH_RESULTS,
    "tool_calls": ATTRIBUTE_NAMES.AI_TOOL_CALLS,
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
                    ATTRIBUTE_NAMES.AI_RESPONSES,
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
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )

                if res.meta.billed_units.output_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS,
                        res.meta.billed_units.output_tokens,
                    )

                if (
                    res.meta.billed_units.input_tokens is not None
                    and res.meta.billed_units.output_tokens is not None
                ):
                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.billed_units.input_tokens
                        + res.meta.billed_units.output_tokens,
                    )
            elif hasattr(res.meta, "tokens"):
                if res.meta.tokens.input_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.tokens.input_tokens,
                    )

                if res.meta.tokens.output_tokens is not None:
                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_OUTPUT_TOKENS,
                        res.meta.tokens.output_tokens,
                    )

                if (
                    res.meta.tokens.input_tokens is not None
                    and res.meta.tokens.output_tokens is not None
                ):
                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.tokens.input_tokens + res.meta.tokens.output_tokens,
                    )

            if hasattr(res.meta, "warnings"):
                set_data_normalized(
                    span, ATTRIBUTE_NAMES.AI_WARNINGS, res.meta.warnings
                )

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
                ATTRIBUTE_NAMES.SENTRY_OP: consts.OP.GEN_AI_CHAT,
                ATTRIBUTE_NAMES.SENTRY_ORIGIN: CohereIntegration.origin,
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
                    ATTRIBUTE_NAMES.AI_INPUT_MESSAGES,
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
            set_data_normalized(span, ATTRIBUTE_NAMES.AI_STREAMING, False)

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
                ATTRIBUTE_NAMES.SENTRY_OP: consts.OP.GEN_AI_EMBEDDINGS,
                ATTRIBUTE_NAMES.SENTRY_ORIGIN: CohereIntegration.origin,
            },
        ) as span:
            if (
                "texts" in kwargs
                and sentry_sdk.get_client().options["data_collection"]["gen_ai"][
                    "inputs"
                ]
            ):
                if isinstance(kwargs["texts"], str):
                    set_data_normalized(
                        span, ATTRIBUTE_NAMES.AI_TEXTS, [kwargs["texts"]]
                    )
                elif (
                    isinstance(kwargs["texts"], list)
                    and len(kwargs["texts"]) > 0
                    and isinstance(kwargs["texts"][0], str)
                ):
                    set_data_normalized(
                        span, ATTRIBUTE_NAMES.AI_INPUT_MESSAGES, kwargs["texts"]
                    )

            if "model" in kwargs:
                set_data_normalized(span, ATTRIBUTE_NAMES._AI_MODEL_ID, kwargs["model"])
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
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_INPUT_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )

                    span.set_attribute(
                        ATTRIBUTE_NAMES.GEN_AI_USAGE_TOTAL_TOKENS,
                        res.meta.billed_units.input_tokens,
                    )
            return res

    return new_embed
