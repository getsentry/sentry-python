from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.utils import package_version

try:
    from opentelemetry.metrics import NoOpMeterProvider
    from opentelemetry.trace import NoOpTracerProvider
    from pydantic_ai import InstrumentationSettings
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")

SPAN_ORIGIN = "auto.ai.pydantic_ai"

PYDANTIC_AI_VERSION = package_version("pydantic-ai-slim")

try:
    OTEL_INSTRUMENTATION_SETTINGS = InstrumentationSettings(
        tracer_provider=NoOpTracerProvider(),
        meter_provider=NoOpMeterProvider(),
        include_binary_content=False,
        version=6,
    )
except ValueError:
    OTEL_INSTRUMENTATION_SETTINGS = InstrumentationSettings(
        tracer_provider=NoOpTracerProvider(),
        meter_provider=NoOpMeterProvider(),
        include_binary_content=False,
        version=5,
    )
