import pytest

try:
    import google
except ImportError:
    google = None  # type: ignore[assignment]


@pytest.fixture
def nonstreaming_google_genai_model_response():
    return google.genai.types.GenerateContentResponse(
        response_id="resp_123",
        candidates=[
            google.genai.types.Candidate(
                content=google.genai.types.Content(
                    role="model",
                    parts=[
                        google.genai.types.Part(
                            text="Hello, how can I help you?",
                        )
                    ],
                ),
                finish_reason="STOP",
            )
        ],
        model_version="gemini/gemini-pro",
        usage_metadata=google.genai.types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10,
            candidates_token_count=20,
            total_token_count=30,
        ),
    )
