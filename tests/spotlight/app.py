"""Test app for the Spotlight job in .github/workflows/ci.yml."""

import os
import time
from urllib.request import urlopen

import sentry_sdk
from sentry_sdk import logger, metrics

value = os.environ.get("TEST_SPOTLIGHT")
sample_rate = os.environ.get("TEST_SAMPLE_RATE")
rate = None if sample_rate is None else float(sample_rate)
sentry_sdk.init(
    spotlight=value == "true" if value in ("true", "false") else value,
    sample_rate=1.0 if rate is None else rate,
    traces_sample_rate=rate,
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
        urlopen(os.environ["TEST_REQUEST_URL"]).close()
    sentry_sdk.flush(timeout=5)
