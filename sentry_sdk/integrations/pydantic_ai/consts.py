from sentry_sdk.integrations import DidNotEnable

try:
    from opentelemetry.metrics import NoOpMeterProvider
    from opentelemetry.trace import NoOpTracerProvider
    from pydantic_ai import InstrumentationSettings
except ImportError:
    raise DidNotEnable("pydantic-ai not installed")

SPAN_ORIGIN = "auto.ai.pydantic_ai"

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
