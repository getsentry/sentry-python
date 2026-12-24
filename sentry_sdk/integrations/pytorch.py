import os
import re
from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.integrations import Integration, _check_minimum_version
from sentry_sdk.scope import add_global_event_processor
from sentry_sdk.utils import (
    capture_internal_exceptions,
    package_version,
    safe_str,
    walk_exception_chain,
)

try:
    # AcceleratorError was added in PyTorch 2.8.
    from torch import AcceleratorError
except ImportError:
    AcceleratorError = None  # type: ignore[misc, assignment]

if TYPE_CHECKING:
    from typing import Optional, Tuple

    from sentry_sdk._types import Event, ExcInfo, Hint


# These CUDA errors leave the context unusable. Messages come from cudaGetErrorString.
_STICKY_CUDA_ERRORS = {
    700: ("cudaErrorIllegalAddress", "an illegal memory access was encountered"),
    702: ("cudaErrorLaunchTimeout", "the launch timed out and was terminated"),
    710: ("cudaErrorAssert", "device-side assert triggered"),
    714: ("cudaErrorHardwareStackError", "hardware stack error"),
    715: ("cudaErrorIllegalInstruction", "an illegal instruction was encountered"),
    716: ("cudaErrorMisalignedAddress", "misaligned address"),
    717: (
        "cudaErrorInvalidAddressSpace",
        "operation not supported on global/shared address space",
    ),
    718: ("cudaErrorInvalidPc", "invalid program counter"),
    719: ("cudaErrorLaunchFailure", "unspecified launch failure"),
}
_CUDA_CODE_BY_MESSAGE = {
    message: code for code, (_, message) in _STICKY_CUDA_ERRORS.items()
}
_CUDA_ERROR_RE = re.compile(
    r"(?:CUDA error|CUDA driver error|Triton Error \[CUDA\]): ([^\n]+)"
)


class PyTorchIntegration(Integration):
    identifier = "pytorch"

    @staticmethod
    def setup_once() -> None:
        version = package_version("torch")
        _check_minimum_version(PyTorchIntegration, version, "torch")

        @add_global_event_processor
        def processor(event: "Event", hint: "Hint") -> "Optional[Event]":
            if sentry_sdk.get_client().get_integration(PyTorchIntegration) is None:
                return event

            pytorch_context: "dict[str, object]" = {}

            run_id = os.environ.get("TORCHELASTIC_RUN_ID")
            if run_id and run_id != "none":
                pytorch_context["run_id"] = run_id

            rank = os.environ.get("RANK")
            if rank is not None:
                pytorch_context["rank"] = rank

            local_rank = os.environ.get("LOCAL_RANK")
            if local_rank is not None:
                pytorch_context["local_rank"] = local_rank

            world_size = os.environ.get("WORLD_SIZE")
            if world_size is not None:
                pytorch_context["world_size"] = world_size

            restart_count = os.environ.get("TORCHELASTIC_RESTART_COUNT")
            if restart_count is not None:
                pytorch_context["restart_count"] = restart_count

            exc_info = hint.get("exc_info")
            if exc_info is not None:
                with capture_internal_exceptions():
                    _apply_cuda_error(event, exc_info, pytorch_context)

            if pytorch_context:
                event.setdefault("contexts", {})["pytorch"] = pytorch_context

            return event


def _find_cuda_error(exc_info: "ExcInfo") -> "Tuple[Optional[int], str]":
    """Return the first CUDA error's code and message, or (None, "") if none was found."""
    for _, exc, _ in walk_exception_chain(exc_info):
        if not isinstance(exc, RuntimeError):
            continue

        message = safe_str(exc)
        match = _CUDA_ERROR_RE.search(message)
        code = None
        if AcceleratorError is not None and isinstance(exc, AcceleratorError):
            code = getattr(exc, "error_code", None)
        elif not match:
            continue

        message = match.group(1).strip() if match else message.partition("\n")[0]
        if not isinstance(code, int):
            code = _CUDA_CODE_BY_MESSAGE.get(message)
        return code, message

    return None, ""


def _apply_cuda_error(
    event: "Event", exc_info: "ExcInfo", pytorch_context: "dict[str, object]"
) -> None:
    code, message = _find_cuda_error(exc_info)
    if code is None and not message:
        return

    pytorch_context["cuda_error_code"] = str(code) if code is not None else "unknown"
    if code is not None and code in _STICKY_CUDA_ERRORS:
        pytorch_context["cuda_error"] = _STICKY_CUDA_ERRORS[code][0]
        event["level"] = "fatal"

    # An asynchronous CUDA failure can surface at an unrelated Python call.
    if not event.get("fingerprint"):
        event["fingerprint"] = ["cuda", str(code) if code is not None else message]
