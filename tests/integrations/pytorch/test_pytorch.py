from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import torch
from torch.distributed.launcher.api import LaunchConfig, elastic_launch

import sentry_sdk
from sentry_sdk.integrations.pytorch import PyTorchIntegration

if TYPE_CHECKING:
    from collections.abc import Callable

    from sentry_sdk._types import Event


def worker() -> "dict[str, Any]":
    events: "list[Event]" = []
    sentry_sdk.init(
        integrations=[PyTorchIntegration()],
        before_send=lambda event, hint: events.append(event),
    )
    try:
        torch.ones(2, 3) @ torch.ones(2, 3)
    except RuntimeError:
        sentry_sdk.capture_exception()

    (event,) = events
    assert "fingerprint" not in event
    return dict(event["contexts"])


def test_torchrun_context() -> None:
    config = LaunchConfig(
        min_nodes=1,
        max_nodes=1,
        nproc_per_node=2,
        run_id="run-42",
        rdzv_backend="c10d",
        rdzv_endpoint="localhost:0",
        local_addr="localhost",
        max_restarts=0,
        monitor_interval=0.1,
    )
    results = elastic_launch(config, worker)()

    assert results[0]["pytorch"] == {
        "run_id": "run-42",
        "rank": "0",
        "local_rank": "0",
        "world_size": "2",
        "restart_count": "0",
    }

    assert results[1]["pytorch"] == {
        "run_id": "run-42",
        "rank": "1",
        "local_rank": "1",
        "world_size": "2",
        "restart_count": "0",
    }


@pytest.mark.parametrize(
    "initialized, device_count, local_rank, expected_device",
    [(False, 4, "2", 2), (False, 1, "2", 0), (True, 4, "2", 2), (True, 4, "", None)],
)
def test_gpu_context(
    sentry_init: "Callable[..., None]",
    capture_events: "Callable[[], list[Event]]",
    monkeypatch: pytest.MonkeyPatch,
    initialized: bool,
    device_count: int,
    local_rank: str,
    expected_device: "int | None",
) -> None:
    monkeypatch.setattr("sentry_sdk.integrations._processed_integrations", set())
    monkeypatch.setattr("sentry_sdk.scope.global_event_processors", [])
    monkeypatch.setattr(PyTorchIntegration, "_gpu_contexts", {})
    monkeypatch.setenv("LOCAL_RANK", local_rank)
    monkeypatch.setattr(torch.version, "cuda", "12.8")
    monkeypatch.setattr(torch.cuda, "is_initialized", lambda: initialized)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: device_count)
    queued: "list[tuple[Callable[[], None], object]]" = []
    monkeypatch.setattr(torch.cuda, "_queued_calls", queued)
    devices: list[int] = []

    def get_properties(device: int) -> SimpleNamespace:
        devices.append(device)
        return SimpleNamespace(
            name="NVIDIA H100",
            major=9,
            minor=0,
            total_memory=80 * 1024**3,
            uuid=f"GPU-{device}",
        )

    monkeypatch.setattr(torch.cuda, "get_device_properties", get_properties)
    sentry_init(integrations=[PyTorchIntegration()], default_integrations=False)
    events = capture_events()

    if not initialized:
        sentry_sdk.capture_exception(RuntimeError("before CUDA initialization"))
        assert "gpu" not in events.pop()["contexts"]
        assert devices == []
        for callback, _ in queued:
            callback()

    sentry_sdk.capture_exception(RuntimeError("CUDA error: misaligned address"))
    (error,) = events
    if expected_device is None:
        assert "gpu" not in error["contexts"]
    else:
        assert error["contexts"]["gpu"] == {
            "name": "NVIDIA H100",
            "vendor_name": "NVIDIA",
            "api_type": "CUDA",
            "memory_size": 81920,
            "compute_capability": "9.0",
            "cuda_runtime_version": "12.8",
            "uuid": f"GPU-{expected_device}",
        }

    with sentry_sdk.new_scope() as scope:
        scope.set_context("gpu", {"name": "custom"})
        sentry_sdk.capture_exception(RuntimeError("CUDA error: out of memory"))
    assert events[-1]["contexts"]["gpu"] == {"name": "custom"}
    assert devices == list(range(device_count))


@pytest.mark.parametrize(
    "message, expected_device",
    [
        (
            "CUDA out of memory. Tried to allocate 2.00 GiB (GPU 1; 8.00 GiB total capacity)",
            1,
        ),
        (
            "CUDA out of memory. Tried to allocate 2.00 GiB. GPU 0 has a total capacity of 8.00 GiB",
            0,
        ),
        (
            "CUDA error: device-side assert triggered\n1 CUDA device-side assertion failures were found on GPU #1!\n  Device that launched kernel = 1",
            1,
        ),
        (
            "CUDA error: device-side assert triggered\n  Device that launched kernel = 9",
            None,
        ),
        (
            "CUDA error: device-side assert triggered\n  Device that launched kernel = 0\n  Device that launched kernel = 1",
            None,
        ),
    ],
)
def test_gpu_from_exception(
    sentry_init: "Callable[..., None]",
    capture_events: "Callable[[], list[Event]]",
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    expected_device: "int | None",
) -> None:
    monkeypatch.setenv("LOCAL_RANK", "2")
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()
    monkeypatch.setattr(
        PyTorchIntegration, "_gpu_contexts", {i: {"uuid": f"GPU-{i}"} for i in range(3)}
    )
    try:
        raise ValueError("Training step failed") from RuntimeError(message)
    except ValueError:
        sentry_sdk.capture_exception()

    (event,) = events
    if expected_device is None:
        assert "gpu" not in event["contexts"]
    else:
        assert event["contexts"]["gpu"]["uuid"] == f"GPU-{expected_device}"


@pytest.mark.parametrize(
    "prefix", ["CUDA error", "CUDA driver error", "Triton Error [CUDA]"]
)
def test_cuda_runtime_error(
    sentry_init: "Callable[..., None]",
    capture_events: "Callable[[], list[Event]]",
    prefix: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RANK", "3")
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    sentry_sdk.capture_exception(
        RuntimeError(
            f"{prefix}: an illegal memory access was encountered\n"
            "CUDA kernel errors might be asynchronously reported at some other API call."
        )
    )

    (event,) = events
    assert event["level"] == "fatal"
    pytorch_context = event["contexts"]["pytorch"]
    assert pytorch_context["rank"] == "3"
    assert pytorch_context["cuda_error_code"] == "700"
    assert pytorch_context["cuda_error"] == "cudaErrorIllegalAddress"
    assert event["fingerprint"] == ["cuda", "700"]


@pytest.mark.skipif(
    not hasattr(torch, "AcceleratorError"), reason="Requires torch 2.8+"
)
@pytest.mark.parametrize(
    "message, code",
    [
        ("assertion failed in kernel", 710),
        ("device-side assert triggered\nDetails", None),
    ],
)
def test_wrapped_accelerator_error(
    sentry_init: "Callable[..., None]",
    capture_events: "Callable[[], list[Event]]",
    message: str,
    code: "int | None",
) -> None:
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    exc = torch.AcceleratorError(message)
    if code is not None:
        exc.error_code = code  # type: ignore[attr-defined]
    try:
        raise ValueError("Training step failed") from exc
    except ValueError:
        sentry_sdk.capture_exception()

    (event,) = events
    assert event["level"] == "fatal"
    assert event["contexts"]["pytorch"]["cuda_error_code"] == "710"
    assert event["contexts"]["pytorch"]["cuda_error"] == "cudaErrorAssert"
    assert event["fingerprint"] == ["cuda", "710"]


def test_unknown_cuda_error(
    sentry_init: "Callable[..., None]",
    capture_events: "Callable[[], list[Event]]",
) -> None:
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    sentry_sdk.capture_exception(RuntimeError("CUDA error: out of memory"))

    (event,) = events
    assert event["level"] == "error"
    assert event["contexts"]["pytorch"]["cuda_error_code"] == "unknown"
    assert "cuda_error" not in event["contexts"]["pytorch"]
    assert event["fingerprint"] == ["cuda", "out of memory"]
