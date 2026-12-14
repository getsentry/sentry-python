import pytest

try:
    import anthropic
except ImportError:
    anthropic = None  # type: ignore[assignment]


@pytest.fixture
def nonstreaming_anthropic_model_response():
    return anthropic.types.Message(
        id="msg_123",
        type="message",
        role="assistant",
        model="claude-3-opus-20240229",
        content=[
            anthropic.types.TextBlock(
                type="text",
                text="Hello, how can I help you?",
            )
        ],
        stop_reason="end_turn",
        stop_sequence=None,
        usage=anthropic.types.Usage(
            input_tokens=10,
            output_tokens=20,
        ),
    )
