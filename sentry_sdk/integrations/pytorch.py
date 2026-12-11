"""
PyTorch / CUDA integration: groups CUDA errors by error code, adds GPU and job
facts to events, and can arm CUDA coredumps.

With dumps armed, the driver aborts the process after writing the dump, so
Python never sees the error. A detached watcher process uploads the dump.
"""

import contextvars
import gzip
import hashlib
import io
import json
import os
import queue
import random
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from importlib.util import find_spec
from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.attachments import Attachment
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.scope import Scope, add_global_event_processor
from sentry_sdk.serializer import serialize
from sentry_sdk.transport import HttpTransport
from sentry_sdk.utils import (
    capture_internal_exceptions,
    logger,
    package_version,
    parse_version,
)

try:
    import resource
except ImportError:
    resource = None  # type: ignore[assignment]

try:
    import pynvml  # type: ignore
except ImportError:
    pynvml = None

if TYPE_CHECKING:
    from typing import Any, BinaryIO, Callable, Dict, Optional, Set, Tuple

    from sentry_sdk._types import Event, Hint
    from sentry_sdk.envelope import Item

# torch isn't imported: the watcher runs this module right after the crash, and
# importing torch would only delay the upload.
if find_spec("torch") is None:
    raise DidNotEnable("PyTorch is not installed")


# CUDA errors that leave the CUDA context unusable ("sticky"). Messages are
# cudaGetErrorString's.
STICKY_CUDA_ERRORS = {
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
CUDA_ERROR_CODE_BY_MESSAGE = {
    message: code for code, (_, message) in STICKY_CUDA_ERRORS.items()
}

CUDA_ERROR_MESSAGE_RE = re.compile(
    r"(?:CUDA error|CUDA driver error|Triton Error \[CUDA\]): ([^\n]+)"
)

# Equal to CUDA_COREDUMP_FILE when the SDK, not the user, armed this process or
# the ancestor it inherited the variables from.
COREDUMP_ARMED_ENV = "SENTRY_CUDA_COREDUMP_ARMED"

COREDUMP_MODES = ("off", "on_repeat", "sampled", "always")

COREDUMP_MODE_ENV = "SENTRY_CUDA_COREDUMPS"

# Never add `skip_abort` (it can swallow the error) or `no_errbar_at_exit` (the
# dump loses the fault location).
COREDUMP_GENERATION_FLAGS = (
    "skip_nonrelocated_elf_images,skip_global_memory,skip_shared_memory,"
    "skip_local_memory,skip_constbank_memory"
)
# In-driver gzip (the dump is written as `<path>.gz`) exists from R590 on.
COREDUMP_GZIP_MIN_DRIVER = 590

COREDUMP_MARKER_MAX_AGE_SECONDS = 24 * 60 * 60

# Larger dumps aren't uploaded; a summary event is sent instead.
COREDUMP_MAX_UPLOAD_BYTES = 100 * 1024 * 1024

# Larger dumps are gzipped before upload. The server refuses to fetch more than
# 256 MiB, and real dumps reach that uncompressed.
COREDUMP_GZIP_THRESHOLD_BYTES = 16 * 1024 * 1024

COREDUMP_ATTACHMENT_TYPE = "event.nv_cudadump"

# Shared with sentry-gpu-agent, which uploads from the same directory: whoever
# uploads a dump first claims it by renaming it to `<dump>.uploading`. A confirmed
# upload leaves a `<dump>.sent` marker.
COREDUMP_SUFFIXES = (".nvcudmp", ".nvcudmp.gz")
COREDUMP_CLAIMED_SUFFIX = ".uploading"
COREDUMP_SENT_SUFFIX = ".sent"
# A claim this old belongs to an uploader that died.
COREDUMP_STALE_CLAIM_SECONDS = 60 * 60
# The node agent ignores older sidecars.
SIDECAR_MAX_AGE_SECONDS = 7 * 24 * 60 * 60

SIDECAR_REFRESH_DELAY_SECONDS = 0.5
SIDECAR_SCOPE_SETTERS = (
    "set_user",
    "set_tag",
    "set_tags",
    "remove_tag",
    "set_context",
    "remove_context",
)

WATCHER_POLL_SECONDS = 0.5
# How long after the process its children may still crash.
CHILD_GRACE_SECONDS = 10
# An unclaimed dump untouched this long is complete, and nobody is about to claim it.
COREDUMP_ABANDONED_SECONDS = 60

# Before this, coredumps and CUPTI (profilers) can't be used together.
COREDUMP_WITH_CUPTI_MIN_CUDA = (13, 5)

_gpu_context: "Optional[Dict[str, Any]]" = None
_job_context: "Dict[str, Any]" = {}
_sidecar: "Optional[_Sidecar]" = None


class PyTorchIntegration(Integration):
    identifier = "pytorch"

    def __init__(
        self,
        cuda_coredumps: str = "off",
        cuda_coredump_dir: "Optional[str]" = None,
        cuda_coredump_sample_rate: float = 0.125,
        cuda_coredump_key: "Optional[str]" = None,
        cuda_coredump_keep: int = 5,
        cuda_coredump_keep_bytes: int = 2 * 1024**3,
        cuda_coredump_cpu_core: bool = False,
    ) -> None:
        """
        :param cuda_coredumps: When to arm CUDA coredumps: ``"off"`` (default),
            ``"on_repeat"`` (arm a run when the previous run of the same job and
            rank failed with a sticky CUDA error), ``"sampled"`` (arm a fraction
            of processes) or ``"always"``. The ``SENTRY_CUDA_COREDUMPS``
            environment variable overrides it. A GPU crash always ends an armed
            process. On an H100 an armed process can learn of a bad write 50-100 ms
            late: until then it may use wrong results, and if it ends before that,
            there is no error and no dump. ``before_send`` can't run on the
            event of a dump, so with ``before_send`` set that event carries no
            user, tags or contexts from the scope.
        :param cuda_coredump_dir: Node-local directory for dumps and markers.
            Defaults to ``<tempdir>/sentry-cuda-<uid>``, which only this user can
            open. Anyone else who can write to a directory set here can block an
            upload or delete a dump.
        :param cuda_coredump_sample_rate: Fraction of processes armed in
            ``"sampled"`` mode. In a large enough job that is every
            ``round(1 / rate)``-th rank, so a bug that hits all ranks is captured.
        :param cuda_coredump_key: Identifies "the same job" for ``"on_repeat"``.
            Defaults to the SLURM job id, the torchrun run id, or the command line.
        :param cuda_coredump_keep: How many dumps to keep in the dump directory.
            Older ones are removed first, uploaded ones before the rest.
        :param cuda_coredump_keep_bytes: Total size the kept dumps may take.
        :param cuda_coredump_cpu_core: Leave ``RLIMIT_CORE`` alone in armed
            processes, so the system's limit decides about CPU core files. By
            default no core file is written, not even through a ``core_pattern``
            pipe. A GPU crash always aborts an armed process, so each one would
            write a core file, about as big as the memory in use.
        """
        if cuda_coredumps not in COREDUMP_MODES:
            raise ValueError(
                "Invalid value for cuda_coredumps: %r (must be one of %s)"
                % (cuda_coredumps, ", ".join(COREDUMP_MODES))
            )
        self.cuda_coredumps = cuda_coredumps
        # The app may change its working directory later.
        self.cuda_coredump_dir = cuda_coredump_dir and os.path.abspath(
            cuda_coredump_dir
        )
        self.cuda_coredump_sample_rate = cuda_coredump_sample_rate
        self.cuda_coredump_key = cuda_coredump_key
        self.cuda_coredump_keep = cuda_coredump_keep
        self.cuda_coredump_keep_bytes = cuda_coredump_keep_bytes
        self.cuda_coredump_cpu_core = cuda_coredump_cpu_core

    @staticmethod
    def setup_once() -> None:
        version = package_version("torch")
        # Source builds can lack package metadata.
        if version is not None:
            _check_minimum_version(PyTorchIntegration, version, "torch")

        global _gpu_context, _job_context
        with capture_internal_exceptions():
            _job_context = _read_job_context()
        with capture_internal_exceptions():
            _gpu_context = _read_gpu_context(_job_context.get("local_rank"))

        @add_global_event_processor
        def process_cuda_event(event: "Event", hint: "Hint") -> "Optional[Event]":
            integration = sentry_sdk.get_client().get_integration(PyTorchIntegration)
            if integration is None or event.get("type") == "transaction":
                return event

            with capture_internal_exceptions():
                integration._apply_to_event(event, hint)

            # An error is the last thing some processes do before they crash.
            if _sidecar is not None and event.get("level") in ("error", "fatal"):
                with capture_internal_exceptions():
                    _sidecar.write()

            return event

    def setup_once_with_options(
        self, options: "Optional[Dict[str, Any]]" = None
    ) -> None:
        with capture_internal_exceptions():
            self._maybe_arm_coredumps(options or {})

    def _apply_to_event(self, event: "Event", hint: "Hint") -> None:
        contexts = event.setdefault("contexts", {})
        tags = event.setdefault("tags", {})

        if _gpu_context is not None:
            gpu = dict(_gpu_context)
            cuda_runtime = _cuda_runtime_version()
            if cuda_runtime is not None:
                gpu["cuda_runtime_version"] = cuda_runtime
            contexts.setdefault("gpu", gpu)
        if _job_context:
            contexts.setdefault("job", _job_context)
        # Read per event: forked workers (DataLoader) have their own pid.
        pid = os.getpid()
        process = contexts.get("process")
        if process is None or isinstance(process, dict):
            contexts["process"] = dict({"pid": pid}, **(process or {}))
        for tag, value in _gpu_job_tags(pid).items():
            tags.setdefault(tag, value)

        exc_info = hint.get("exc_info") if hint else None
        error = _find_cuda_error(exc_info[1] if exc_info else None)
        if error is None:
            return

        code, message = error
        tags["cuda.error_code"] = str(code) if code is not None else "unknown"
        if code in STICKY_CUDA_ERRORS:
            tags["cuda.error"] = STICKY_CUDA_ERRORS[code][0]
            event["level"] = "fatal"
            if _coredump_mode(self.cuda_coredumps) == "on_repeat":
                with capture_internal_exceptions():
                    self._write_repeat_marker(code)

        # The stack only tells where an asynchronous CUDA error surfaced.
        if not event.get("fingerprint"):
            event["fingerprint"] = [
                "cuda",
                str(code) if code is not None else message,
            ]

    def _maybe_arm_coredumps(self, options: "Dict[str, Any]") -> None:
        # Inherited from an armed ancestor: this process decides for itself. Once
        # CUDA is up the driver has read them, so the ancestor's watcher has to
        # upload this process's dump.
        inherited = os.environ.get(COREDUMP_ARMED_ENV)
        if (
            inherited
            and inherited == os.environ.get("CUDA_COREDUMP_FILE")
            and not _cuda_initialized()
        ):
            for name in (
                COREDUMP_ARMED_ENV,
                "CUDA_COREDUMP_FILE",
                "CUDA_COREDUMP_GENERATION_FLAGS",
                "CUDA_ENABLE_COREDUMP_ON_EXCEPTION",
            ):
                os.environ.pop(name, None)

        mode = _coredump_mode(self.cuda_coredumps)
        if mode == "off":
            return

        # In a frozen app, sys.executable is the app itself.
        if not sys.platform.startswith("linux") or getattr(sys, "frozen", False):
            logger.debug("[PyTorch] CUDA coredumps need Linux and a Python executable")
            return
        if not options.get("dsn"):
            logger.debug("[PyTorch] Not arming CUDA coredumps: no DSN")
            return
        if "CUDA_COREDUMP_FILE" in os.environ or (
            "CUDA_ENABLE_COREDUMP_ON_EXCEPTION" in os.environ
        ):
            logger.info(
                "[PyTorch] CUDA coredump variables are already set; leaving them alone"
            )
            return
        if _cuda_initialized():
            logger.warning(
                "[PyTorch] Not arming CUDA coredumps: CUDA is already initialized. "
                "Call sentry_sdk.init() before using the GPU."
            )
            return
        cupti = _cupti_in_use()
        if cupti is not None and not _dumps_work_with_cupti():
            logger.warning(
                "[PyTorch] Not arming CUDA coredumps: CUPTI is in use (%s), and "
                "before CUDA 13.5 the driver doesn't support coredumps alongside it.",
                cupti,
            )
            return

        dump_dir = self._dump_dir()
        if dump_dir is None:
            return
        marker = self._repeat_marker_path(dump_dir)
        previous_error_code = None
        if mode == "always":
            reason = "always"
        elif mode == "sampled":
            if not _sampled(self.cuda_coredump_sample_rate):
                return
            reason = "sampled"
        else:
            previous_error_code = _read_recent_marker(marker)
            if previous_error_code is None:
                return
            reason = "on_repeat"

        self._arm_coredumps(options, dump_dir, reason, marker, previous_error_code)

    def _arm_coredumps(
        self,
        options: "Dict[str, Any]",
        dump_dir: str,
        reason: str,
        marker: str,
        previous_error_code: "Optional[int]",
    ) -> None:
        global _sidecar
        _prune_dumps(
            dump_dir, self.cuda_coredump_keep - 1, self.cuda_coredump_keep_bytes
        )
        pid = os.getpid()
        # The driver fills in %h (the hostname, which keeps pods apart) and %p.
        token = "%d-%s" % (time.time(), os.urandom(3).hex())
        dump_name = "%h.%p." + token + ".nvcudmp"
        dump_path = os.path.join(
            dump_dir,
            dump_name.replace("%h", socket.gethostname()).replace("%p", str(pid)),
        )

        flags = COREDUMP_GENERATION_FLAGS
        driver = parse_version((_gpu_context or {}).get("driver_version") or "")
        if driver and driver[0] >= COREDUMP_GZIP_MIN_DRIVER:
            flags += ",gzip_compress"

        sidecar = _Sidecar(
            dump_path + ".json",
            {
                "pid": pid,
                "token": token,
                "marker": os.path.basename(marker),
                "reason": reason,
                "previous_error_code": previous_error_code,
                "armed_at": time.time(),
                "keep": self.cuda_coredump_keep,
                "keep_bytes": self.cuda_coredump_keep_bytes,
                "options": {
                    key: options.get(key)
                    for key in (
                        "dsn",
                        "release",
                        "environment",
                        "server_name",
                        "dist",
                        "http_proxy",
                        "https_proxy",
                        "ca_certs",
                        "cert_file",
                        "key_file",
                    )
                },
                "tags": _gpu_job_tags(pid),
                "contexts": {
                    key: value
                    for key, value in (
                        ("gpu", _gpu_context),
                        ("job", _job_context),
                        ("process", {"pid": pid}),
                    )
                    if value
                },
            },
            # before_send can't filter what the watcher sends, so don't hand it
            # anything the user might filter.
            with_scope=options.get("before_send") is None,
        )
        sidecar.write()

        # Started before the env vars are set, so the watcher never arms itself.
        _start_watcher(sidecar.path)

        for name in SIDECAR_SCOPE_SETTERS:
            setattr(Scope, name, _refreshing_sidecar(getattr(Scope, name)))
        _sidecar = sidecar

        # Child processes inherit these; the watcher finds their dumps by the token.
        os.environ["CUDA_ENABLE_COREDUMP_ON_EXCEPTION"] = "1"
        os.environ["CUDA_COREDUMP_GENERATION_FLAGS"] = flags
        os.environ["CUDA_COREDUMP_FILE"] = os.path.join(dump_dir, dump_name)
        os.environ[COREDUMP_ARMED_ENV] = os.environ["CUDA_COREDUMP_FILE"]

        # The driver calls abort() after the dump: don't also write a CPU core file.
        if resource is not None and not self.cuda_coredump_cpu_core:
            with capture_internal_exceptions():
                _, hard = resource.getrlimit(resource.RLIMIT_CORE)
                # The kernel ignores a limit of 0 if core_pattern is a pipe, but not 1.
                resource.setrlimit(resource.RLIMIT_CORE, (1 if hard else 0, hard))

        logger.info("[PyTorch] CUDA coredumps armed (%s): %s", reason, dump_path)

    def _dump_dir(self) -> "Optional[str]":
        """None if the default directory can't be trusted."""
        if self.cuda_coredump_dir:
            os.makedirs(self.cuda_coredump_dir, exist_ok=True)
            return self.cuda_coredump_dir

        tmp = tempfile.gettempdir()
        path = os.path.join(tmp, "sentry-cuda-%d" % os.geteuid())
        # Without the sticky bit, others could swap our directory for their own.
        tmp_mode = os.stat(tmp).st_mode
        if tmp_mode & 0o022 and not tmp_mode & stat.S_ISVTX:
            problem = "%s is writable by others without the sticky bit" % tmp
        elif not _private_dir(path):
            problem = "%s isn't a directory only this user can open" % path
        else:
            return path
        logger.warning(
            "[PyTorch] Not using the default CUDA coredump directory: %s. Set "
            "cuda_coredump_dir to a directory of your own.",
            problem,
        )
        return None

    def _repeat_marker_path(self, dump_dir: str) -> str:
        key = (
            self.cuda_coredump_key
            or _job_context.get("id")
            or " ".join(sys.argv)
            or "python"
        )
        key = "%s.rank%s" % (key, _job_context.get("rank") or 0)
        # Hashed because a command line can be too long, or hold a secret.
        name = hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()
        return os.path.join(_marker_dir(dump_dir), name + ".json")

    def _write_repeat_marker(self, code: int) -> None:
        dump_dir = self._dump_dir()
        if dump_dir is None or not _private_dir(_marker_dir(dump_dir)):
            return
        _write_private(
            self._repeat_marker_path(dump_dir),
            json.dumps({"error_code": code, "time": time.time()}),
        )


def _coredump_mode(option: str) -> str:
    mode = os.environ.get(COREDUMP_MODE_ENV, "").strip().lower()
    if mode == "on":
        return "always"
    if mode in COREDUMP_MODES:
        return mode
    if mode:
        logger.warning(
            "[PyTorch] Ignoring %s=%r, expected one of %s",
            COREDUMP_MODE_ENV,
            mode,
            ", ".join(COREDUMP_MODES + ("on",)),
        )
    return option


def _gpu_job_tags(pid: int) -> "Dict[str, str]":
    tags = {"process.pid": str(pid)}
    if _gpu_context and _gpu_context.get("uuid"):
        tags["gpu.uuid"] = _gpu_context["uuid"]
    for tag, key in (
        ("node", "node"),
        ("job.id", "id"),
        ("rank", "rank"),
        ("local_rank", "local_rank"),
    ):
        if _job_context.get(key) is not None:
            tags[tag] = str(_job_context[key])
    return tags


def _find_cuda_error(
    exc: "Optional[BaseException]",
) -> "Optional[Tuple[Optional[int], str]]":
    """Returns (error code, message) of the first CUDA error in the chain."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        message = str(exc)
        match = CUDA_ERROR_MESSAGE_RE.search(message)
        cuda_message = match.group(1).strip() if match else message.split("\n")[0]

        if any(
            cls.__name__ == "AcceleratorError"
            and cls.__module__.split(".")[0] == "torch"
            for cls in type(exc).__mro__
        ):
            code = getattr(exc, "error_code", None)
            if not isinstance(code, int):
                code = CUDA_ERROR_CODE_BY_MESSAGE.get(cuda_message)
            return code, cuda_message

        if isinstance(exc, RuntimeError) and match:
            return CUDA_ERROR_CODE_BY_MESSAGE.get(cuda_message), cuda_message

        exc = exc.__cause__ or exc.__context__
    return None


def _read_job_context() -> "Dict[str, Any]":
    env = os.environ

    def first(*names: str) -> "Optional[str]":
        for name in names:
            value = env.get(name)
            # torchrun's default rendezvous id is the literal "none".
            if value and value != "none":
                return value
        return None

    def first_int(*names: str) -> "Optional[int]":
        value = first(*names)
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None

    job: "Dict[str, Any]" = {}
    if env.get("SLURM_JOB_ID"):
        job["scheduler"] = "slurm"
    elif first("TORCHELASTIC_RUN_ID"):
        job["scheduler"] = "torchelastic"
    elif env.get("KUBERNETES_SERVICE_HOST"):
        job["scheduler"] = "kubernetes"

    values = {
        "id": first("SLURM_JOB_ID", "TORCHELASTIC_RUN_ID"),
        "name": first("SLURM_JOB_NAME"),
        # RANK first: under torchrun inside SLURM, SLURM_PROCID is the
        # launcher's index, not the worker's rank.
        "rank": first_int("RANK", "SLURM_PROCID"),
        "local_rank": first_int("LOCAL_RANK", "SLURM_LOCALID"),
        "world_size": first_int("WORLD_SIZE", "SLURM_NTASKS"),
        "restart_count": first_int("TORCHELASTIC_RESTART_COUNT", "SLURM_RESTART_COUNT"),
        "node": first("NODE_NAME", "KUBERNETES_NODE_NAME", "SLURMD_NODENAME")
        or socket.gethostname(),
    }
    if env.get("KUBERNETES_SERVICE_HOST"):
        values["pod"] = first("POD_NAME", "HOSTNAME")
        values["namespace"] = first("POD_NAMESPACE")

    job.update((key, value) for key, value in values.items() if value is not None)
    return job


def _nvml(nvml: "Any", func_name: str, *args: "Any") -> "Any":
    func = getattr(nvml, func_name, None)
    if func is None:
        return None
    try:
        value = func(*args)
    except nvml.NVMLError:
        return None
    return value.decode() if isinstance(value, bytes) else value


def _nvml_device_handle(nvml: "Any", local_rank: "Optional[int]") -> "Any":
    """None if it isn't clear which GPU this process uses."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is None:
        entries = [str(i) for i in range(nvml.nvmlDeviceGetCount())]
    else:
        entries = [entry.strip() for entry in visible.split(",") if entry.strip()]

    if len(entries) == 1:
        entry = entries[0]
    elif local_rank is not None and local_rank < len(entries):
        entry = entries[local_rank]
    else:
        return None

    if entry.startswith(("GPU-", "MIG-")):
        return nvml.nvmlDeviceGetHandleByUUID(entry)
    # Assumes CUDA and NVML number devices the same way, which holds with
    # CUDA_DEVICE_ORDER=PCI_BUS_ID and on nodes with a single GPU model.
    return nvml.nvmlDeviceGetHandleByIndex(int(entry))


def _read_gpu_context(local_rank: "Optional[int]") -> "Optional[Dict[str, Any]]":
    nvml = pynvml
    if nvml is None:
        logger.debug("[PyTorch] nvidia-ml-py is not installed; no GPU context")
        return None

    try:
        nvml.nvmlInit()
    except Exception as e:
        logger.debug("[PyTorch] NVML is not available: %s", e)
        return None

    try:
        gpu: "Dict[str, Any]" = {
            "vendor_name": "NVIDIA",
            "api_type": "CUDA",
            "driver_version": _nvml(nvml, "nvmlSystemGetDriverVersion"),
        }

        try:
            handle = _nvml_device_handle(nvml, local_rank)
        except (nvml.NVMLError, ValueError) as e:
            logger.debug("[PyTorch] Could not find the GPU in use: %s", e)
            handle = None

        if handle is not None:
            gpu["name"] = _nvml(nvml, "nvmlDeviceGetName", handle)
            gpu["uuid"] = _nvml(nvml, "nvmlDeviceGetUUID", handle)

            pci = _nvml(nvml, "nvmlDeviceGetPciInfo", handle)
            if pci is not None:
                bus_id = pci.busId
                gpu["pci_bus_id"] = (
                    bus_id.decode() if isinstance(bus_id, bytes) else bus_id
                )
                gpu["vendor_id"] = "0x%04x" % (pci.pciDeviceId & 0xFFFF)
                gpu["id"] = "0x%04x" % (pci.pciDeviceId >> 16)

            capability = _nvml(nvml, "nvmlDeviceGetCudaComputeCapability", handle)
            if capability is not None:
                gpu["compute_capability"] = "%d.%d" % tuple(capability)

            memory = _nvml(nvml, "nvmlDeviceGetMemoryInfo", handle)
            if memory is not None:
                gpu["memory_size"] = memory.total // (1024 * 1024)  # MiB

        cuda_driver = _nvml(nvml, "nvmlSystemGetCudaDriverVersion_v2")
        if cuda_driver:
            gpu["cuda_driver_version"] = "%d.%d" % (
                cuda_driver // 1000,
                cuda_driver % 1000 // 10,
            )

        return {key: value for key, value in gpu.items() if value is not None}
    finally:
        try:
            nvml.nvmlShutdown()
        except Exception:
            pass


def _cuda_runtime_version() -> "Optional[str]":
    torch = sys.modules.get("torch")
    version = getattr(torch, "version", None)
    return getattr(version, "cuda", None)


def _cuda_initialized() -> bool:
    torch = sys.modules.get("torch")
    cuda = getattr(torch, "cuda", None)
    is_initialized = getattr(cuda, "is_initialized", None)
    return bool(is_initialized()) if is_initialized is not None else False


def _cupti_in_use() -> "Optional[str]":
    """Why CUPTI is (or will be) active in this process, if it is."""
    if os.environ.get("CUDA_INJECTION64_PATH"):
        return "CUDA_INJECTION64_PATH is set"
    nsys = sorted(name for name in os.environ if name.startswith("NSYS_"))
    if nsys:
        return "%s is set" % nsys[0]
    profiler = sys.modules.get("torch.autograd.profiler")
    if getattr(profiler, "_is_profiler_enabled", False):
        return "torch.profiler is running"
    return None


def _dumps_work_with_cupti() -> bool:
    """Both the driver and the CUDA runtime (which ships CUPTI) must be new enough."""
    versions = [(_gpu_context or {}).get("cuda_driver_version") or ""]
    runtime = _cuda_runtime_version()
    if runtime is not None:
        versions.append(runtime)
    return all(
        (parse_version(version) or ()) >= COREDUMP_WITH_CUPTI_MIN_CUDA
        for version in versions
    )


def _sampled(sample_rate: float) -> bool:
    if sample_rate <= 0:
        return False
    rank = _job_context.get("rank")
    period = max(1, round(1 / sample_rate))
    # In a smaller job, rank 0 alone would be more than the sample rate.
    if rank is not None and _job_context.get("world_size", 0) >= period:
        return rank % period == 0
    return random.random() < sample_rate


def _private_dir(path: str) -> bool:
    """Creates the directory if needed. Whether only this user can open it."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077
    )


def _marker_dir(dump_dir: str) -> str:
    return os.path.join(dump_dir, "markers-%d" % os.geteuid())


def _open_own(path: str) -> "BinaryIO":
    """Opens a regular file of this user's. In a shared dump directory, others
    could leave a link to one of this user's private files."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink > 1  # 0: just replaced by a newer version, still ours
    ):
        os.close(fd)
        raise PermissionError("not a plain file of this user's: %s" % path)
    return os.fdopen(fd, "rb")


def _write_private(path: str, content: str) -> None:
    """Atomic, 0600, and never through a link somebody left at the path."""
    fd, tmp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        _remove(tmp)
        raise


def _read_recent_marker(path: str) -> "Optional[int]":
    try:
        with _open_own(path) as f:
            marker = json.load(f)
    except (OSError, ValueError):
        return None
    if time.time() - marker.get("time", 0) > COREDUMP_MARKER_MAX_AGE_SECONDS:
        return None
    return marker.get("error_code")


def _start_watcher(sidecar_path: str) -> None:
    # sys.path as it is here, not as a new process would set it up. The fork keeps
    # the watcher out of os.wait() loops in the app.
    code = (
        "import sys; sys.path[:] = %r\n"
        "import os\n"
        "if os.fork(): os._exit(0)\n"
        "from sentry_sdk.integrations.pytorch import _watch\n"
        "_watch(%r)"
    ) % ([path for path in sys.path if isinstance(path, str)], sidecar_path)
    subprocess.run(
        [sys.executable, "-c", code],
        # A sitecustomize may run sentry_sdk.init() in the watcher too.
        env=dict(os.environ, **{COREDUMP_MODE_ENV: "off"}),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # So a Ctrl-C or a launcher's SIGTERM to the process group doesn't
        # take the watcher down with the job.
        start_new_session=True,
        check=True,
    )


class _Sidecar:
    """Rewritten when the scope changes, so the dump event carries what the
    process had when it died."""

    def __init__(self, path: str, data: "Dict[str, Any]", with_scope: bool) -> None:
        self.path = path
        self.data = data
        self.with_scope = with_scope
        self.pid = os.getpid()
        # The scope can change in a signal handler. Unlike a lock or a new
        # thread, put() is safe there.
        self._changes: "queue.SimpleQueue[contextvars.Context]" = queue.SimpleQueue()
        threading.Thread(target=self._refresh, daemon=True).start()

    def schedule_write(self) -> None:
        if os.getpid() == self.pid:
            # The scopes as the changing thread sees them.
            self._changes.put(contextvars.copy_context())

    def _refresh(self) -> None:
        while True:
            context = self._changes.get()
            time.sleep(SIDECAR_REFRESH_DELAY_SECONDS)
            while not self._changes.empty():
                context = self._changes.get()
            with capture_internal_exceptions():
                context.run(self.write)

    def write(self) -> None:
        if os.getpid() != self.pid:
            return  # a forked child, e.g. a DataLoader worker
        scope = sentry_sdk.get_current_scope()._merge_scopes()
        data = dict(self.data, contexts=dict(self.data["contexts"]))
        if self.with_scope:
            data["tags"] = dict(
                data["tags"], **{key: str(value) for key, value in scope._tags.items()}
            )
            data["contexts"].update(scope._contexts)
            data["user"] = scope._user
        trace = scope.get_trace_context()
        data["contexts"].setdefault(
            "trace",
            {"trace_id": trace.get("trace_id"), "span_id": trace.get("span_id")},
        )
        _write_private(self.path, json.dumps(serialize(data)))


def _refreshing_sidecar(setter: "Callable[..., Any]") -> "Callable[..., Any]":
    @wraps(setter)
    def wrapper(self: "Scope", *args: "Any", **kwargs: "Any") -> "Any":
        result = setter(self, *args, **kwargs)
        if _sidecar is not None:
            with capture_internal_exceptions():
                _sidecar.schedule_write()
        return result

    return wrapper


class _CudaCoredumpAttachment(Attachment):
    def to_envelope_item(self) -> "Item":
        item = super().to_envelope_item()
        item.headers["attachment_type"] = COREDUMP_ATTACHMENT_TYPE
        return item


def _exited(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass  # not allowed to signal it, so it exists
    try:
        # A dead process nobody has reaped yet still answers kill(pid, 0).
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[-1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def _remove(*paths: str) -> None:
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


def _dump_name(path: str) -> str:
    if path.endswith(COREDUMP_CLAIMED_SUFFIX):
        return path[: -len(COREDUMP_CLAIMED_SUFFIX)]
    return path


def _sidecar_path(dump: str) -> str:
    dump = _dump_name(dump)
    if dump.endswith(".gz"):
        dump = dump[: -len(".gz")]
    return dump + ".json"


def _prune_dumps(dump_dir: str, keep: int, keep_bytes: int) -> None:
    """Removes uploaded dumps before the rest, oldest first."""
    dumps = []
    now = time.time()
    names = os.listdir(dump_dir)
    for name in names:
        path = os.path.join(dump_dir, name)
        dump = _dump_name(path)
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if info.st_uid != os.geteuid():
            continue  # another user's, in a shared directory
        # ctime, because renaming a dump to claim it doesn't change its mtime.
        age = now - info.st_ctime
        if name.endswith(".nvcudmp.json") and age > SIDECAR_MAX_AGE_SECONDS:
            # Left without a dump: the watcher was killed with its container.
            stem = name[: -len(".json")]
            if not any(n != name and n.startswith(stem) for n in names):
                _remove(path)
        if not dump.endswith(COREDUMP_SUFFIXES):
            continue
        sent = os.path.exists(dump + COREDUMP_SENT_SUFFIX)
        if path != dump:
            removable = age > COREDUMP_STALE_CLAIM_SECONDS
        else:
            removable = sent or age > COREDUMP_ABANDONED_SECONDS
        dumps.append((not sent, info.st_mtime, path, info.st_size, removable))

    count = len(dumps)
    total = sum(dump[3] for dump in dumps)
    for _, _, path, size, removable in sorted(dumps):
        if count <= keep and total <= keep_bytes:
            break
        if not removable:
            continue
        dump = _dump_name(path)
        claimed = dump + COREDUMP_CLAIMED_SUFFIX
        try:
            # Claimed first, so an upload can't start in the meantime.
            os.rename(path, claimed)
            os.unlink(claimed)
        except OSError:
            continue
        logger.debug("[PyTorch] Removed old CUDA coredump %s", dump)
        _remove(dump + COREDUMP_SENT_SUFFIX, _sidecar_path(dump))
        count -= 1
        total -= size


class _ConfirmingTransport(HttpTransport):
    """Remembers which events Relay accepted."""

    TIMEOUT = 300  # covers sending the body, up to COREDUMP_MAX_UPLOAD_BYTES

    def __init__(self, options: "Dict[str, Any]") -> None:
        super().__init__(options)
        self.accepted: "Set[str]" = set()

    # Private, but there is no public way to learn whether Relay accepted an event.
    def _handle_response(self, response: "Any", envelope: "Any") -> None:
        super()._handle_response(response=response, envelope=envelope)
        if envelope is not None and 200 <= response.status < 300:
            self.accepted.add(envelope.headers.get("event_id"))

    def check_key(self) -> str:
        """`accepted`, `refused`, `pending` (ask again later) or `unknown` (Relay can't
        tell).

        Relay answers 200 to an envelope whose key it hasn't looked up yet, and drops it
        later if the key is wrong. Its upload endpoint waits for the lookup; with a
        deferred length, it stores nothing."""
        status = self._post_upload(
            {"Tus-Resumable": "1.0.0", "Upload-Defer-Length": "1"}
        )
        if status == 201:
            return "accepted"
        if status in (401, 403):
            return "refused"
        # Without these headers Relay refuses the request, but with 503 if the
        # endpoint is off.
        if status in (None, 429) or (status == 503 and self._post_upload({}) != 503):
            return "pending"
        logger.warning(
            "[PyTorch] Relay cannot confirm the key (HTTP %s from its upload endpoint)",
            status,
        )
        return "unknown"

    def _post_upload(self, headers: "Dict[str, str]") -> "Optional[int]":
        auth = self._auth
        with capture_internal_exceptions():
            response = self._pool.request(
                "POST",
                "%s://%s%sapi/%s/upload/"
                % (auth.scheme, auth.host, auth.path, auth.project_id),
                headers={"X-Sentry-Auth": auth.to_header(), **headers},
                redirect=False,
            )
            return response.status
        return None


def _send_dump(sidecar: "Dict[str, Any]", dump: str, file: "BinaryIO") -> bool:
    """Sends the event and the dump, unless Relay refuses the key. Whether Relay accepted
    them, as far as it can tell."""
    raw_size = upload_size = os.fstat(file.fileno()).st_size
    filename = os.path.basename(dump)
    gzipped = dump.endswith(".gz")  # compressed by the driver
    if gzipped or raw_size <= COREDUMP_GZIP_THRESHOLD_BYTES:
        payload = file.read(COREDUMP_MAX_UPLOAD_BYTES + 1)
    else:
        # In memory, because the dump may have filled the disk. Stops past the limit.
        buffer = io.BytesIO()
        with gzip.GzipFile(
            filename="", mode="wb", compresslevel=6, fileobj=buffer
        ) as dst:
            while buffer.tell() <= COREDUMP_MAX_UPLOAD_BYTES:
                chunk = file.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
        payload = buffer.getvalue()
        upload_size = len(payload)
        filename += ".gz"
        gzipped = True

    sentry_sdk.init(
        default_integrations=False,
        auto_enabling_integrations=False,
        transport=_ConfirmingTransport,
        **{k: v for k, v in sidecar["options"].items() if v is not None},
    )
    transport = sentry_sdk.get_client().transport
    if not isinstance(transport, _ConfirmingTransport):
        return False
    key = transport.check_key()
    if key == "refused":
        return False

    contexts = {k: v for k, v in sidecar["contexts"].items() if v}
    tags = dict(sidecar["tags"])
    tags["cuda.coredump"] = "uploaded"
    tags["cuda.coredump.armed"] = sidecar["reason"]
    if sidecar.get("previous_error_code") is not None:
        tags["cuda.previous_error_code"] = str(sidecar["previous_error_code"])

    attachments = []
    if upload_size <= COREDUMP_MAX_UPLOAD_BYTES:
        attachments.append(
            _CudaCoredumpAttachment(
                bytes=payload,
                filename=filename,
                content_type=(
                    "application/gzip" if gzipped else "application/octet-stream"
                ),
            )
        )
    else:
        tags["cuda.coredump"] = "too_large"

    contexts["cuda_coredump"] = {
        "size": raw_size,
        "upload_size": upload_size,
        "gzip": gzipped,
        "file": os.path.basename(dump),
    }
    event: "Event" = {
        # The node agent makes the same id, in case it sends this dump again.
        "event_id": uuid.uuid5(uuid.NAMESPACE_URL, os.path.basename(dump)).hex,
        "level": "fatal",
        "timestamp": datetime.fromtimestamp(
            os.fstat(file.fileno()).st_mtime, timezone.utc
        ),
        "exception": {
            "values": [
                {
                    "type": "CUDACoredump",
                    "value": "Process %d aborted after writing a CUDA coredump"
                    % sidecar["pid"],
                    "mechanism": {"type": "cuda_coredump", "handled": False},
                }
            ]
        },
        "tags": tags,
        "contexts": contexts,
        # Placeholder: the server decodes the dump and groups by its contents.
        "fingerprint": ["cuda", "coredump"],
    }
    if sidecar.get("user"):
        event["user"] = sidecar["user"]
    event_id = sentry_sdk.capture_event(event, hint={"attachments": attachments})
    sentry_sdk.flush(timeout=_ConfirmingTransport.TIMEOUT)
    return event_id in transport.accepted and key in ("accepted", "unknown")


def _upload(sidecar: "Dict[str, Any]", dump: str) -> None:
    # If the rename fails, somebody else claimed it first.
    claimed = dump + COREDUMP_CLAIMED_SUFFIX
    try:
        os.rename(dump, claimed)
    except OSError:
        return

    try:
        # Checked after the claim: somebody may have sent and released it since.
        if os.path.lexists(dump + COREDUMP_SENT_SUFFIX):
            return
        with _open_own(claimed) as file:
            accepted = _send_dump(sidecar, dump, file)
        if accepted:
            _write_private(
                dump + COREDUMP_SENT_SUFFIX, json.dumps({"sent_at": time.time()})
            )
    finally:
        # Release the claim: an unconfirmed dump stays for the node agent.
        os.rename(claimed, dump)

    _prune_dumps(os.path.dirname(dump), sidecar["keep"], sidecar["keep_bytes"])


def _child_sidecar(
    parent: "Dict[str, Any]", pid: int, armed_at: float
) -> "Dict[str, Any]":
    """For a child that never ran the SDK. Its rank and GPU aren't known, and the
    parent's would be wrong."""

    def without(values: "Dict[str, Any]", *keys: str) -> "Dict[str, Any]":
        return {key: value for key, value in values.items() if key not in keys}

    contexts = dict(
        parent["contexts"],
        gpu=without(
            parent["contexts"].get("gpu") or {},
            "name",
            "id",
            "uuid",
            "pci_bus_id",
            "compute_capability",
            "memory_size",
        ),
        process={"pid": pid, "parent_pid": parent["pid"]},
        job=without(parent["contexts"].get("job") or {}, "rank", "local_rank"),
    )
    tags = dict(
        without(parent["tags"], "gpu.uuid", "rank", "local_rank"),
        **{"process.pid": str(pid)},
    )
    return dict(parent, pid=pid, armed_at=armed_at, tags=tags, contexts=contexts)


def _upload_child_dumps(
    parent: "Dict[str, Any]", dump_dir: str, seen: "Set[str]"
) -> bool:
    """Child processes inherit the variables but have no watcher of their own.
    Returns whether a dump is still being written."""
    writing = False
    pattern = re.compile(
        r".*\.(\d+)\.%s\.nvcudmp(?:\.gz)?$" % re.escape(parent["token"])
    )
    for name in os.listdir(dump_dir):
        match = pattern.match(name)
        if match is None or name in seen:
            continue
        pid = int(match.group(1))
        if pid == parent["pid"]:
            continue
        dump = os.path.join(dump_dir, name)
        with capture_internal_exceptions():
            mtime = os.lstat(dump).st_mtime
            age = time.time() - mtime
            if not _exited(pid) and age <= COREDUMP_ABANDONED_SECONDS:
                writing = True
                continue
            seen.add(name)
            if os.path.lexists(dump + COREDUMP_SENT_SUFFIX):
                continue
            sidecar_path = _sidecar_path(dump)
            # When the child started isn't known. The node agent takes a sidecar
            # armed before its process started for an earlier process's.
            sidecar = _child_sidecar(parent, pid, armed_at=mtime)
            # For the node agent, in case this upload fails.
            _write_private(sidecar_path, json.dumps(sidecar))
            _upload(sidecar, dump)
    return writing


def _watch(sidecar_path: str) -> None:
    def read_sidecar() -> "Dict[str, Any]":
        with _open_own(sidecar_path) as f:
            return json.load(f)

    sidecar = read_sidecar()
    pid = sidecar["pid"]
    # Not from the sidecar's content, which others may have written.
    dump_path = sidecar_path[: -len(".json")]
    dump_dir = os.path.dirname(dump_path)
    seen: "Set[str]" = set()

    while not _exited(pid):
        time.sleep(WATCHER_POLL_SECONDS)
        with capture_internal_exceptions():
            sidecar = read_sidecar()
        with capture_internal_exceptions():
            _upload_child_dumps(sidecar, dump_dir, seen)
    with capture_internal_exceptions():
        sidecar = read_sidecar()

    marker = os.path.join(_marker_dir(dump_dir), os.path.basename(sidecar["marker"]))
    _remove(marker)
    candidates = (dump_path, dump_path + ".gz")
    claimed = any(os.path.lexists(c + COREDUMP_CLAIMED_SUFFIX) for c in candidates)
    found = [path for path in candidates if os.path.lexists(path)]
    # A claimed dump is being uploaded by the node agent, which needs the sidecar.
    if found and not claimed:
        with capture_internal_exceptions():
            _upload(sidecar, found[0])
    elif not claimed:
        _remove(sidecar_path)

    deadline = time.monotonic() + CHILD_GRACE_SECONDS
    writing = False
    while writing or time.monotonic() < deadline:
        writing = False
        with capture_internal_exceptions():
            writing = _upload_child_dumps(sidecar, dump_dir, seen)
        time.sleep(WATCHER_POLL_SECONDS)
