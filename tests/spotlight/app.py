"""Test app for the Spotlight job in .github/workflows/ci.yml."""

import os
import time

import sentry_sdk
from sentry_sdk import logger, metrics

value = os.environ.get("TEST_SPOTLIGHT")
rate = float(os.environ["TEST_SAMPLE_RATE"])
sentry_sdk.init(
    sample_rate=rate,
    traces_sample_rate=rate,
    spotlight=value == "true" if value in ("true", "false") else value,
)

for test_round in range(int(os.environ["TEST_ROUNDS"])):
    if test_round:
        time.sleep(1)
    with sentry_sdk.start_span(name="test-span"):
        try:
            raise ValueError(f"test-error {test_round}")
        except ValueError as error:
            sentry_sdk.capture_exception(error)
        logger.info("test-log")
        metrics.count("test-metric", 1)
    sentry_sdk.flush(timeout=5)
