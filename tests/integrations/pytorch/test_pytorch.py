import gzip
import importlib.util
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from importlib.util import find_spec

import pytest

import sentry_sdk

FAKE_MODULES = os.path.join(os.path.dirname(__file__), "fake_modules")


def _load_fake(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fake_torch = _load_fake("torch", os.path.join(FAKE_MODULES, "torch", "__init__.py"))
fake_pynvml = _load_fake("pynvml", os.path.join(FAKE_MODULES, "pynvml.py"))

# The integration only needs torch to be importable; it never imports it.
if find_spec("torch") is None:
    sys.modules["torch"] = fake_torch
    from sentry_sdk.integrations import pytorch
    from sentry_sdk.integrations.pytorch import PyTorchIntegration

    del sys.modules["torch"]
else:
    from sentry_sdk.integrations import pytorch
    from sentry_sdk.integrations.pytorch import PyTorchIntegration


DEVICES = [
    {
        "name": "NVIDIA H100 80GB HBM3",
        "uuid": "GPU-aaaaaaaa-0000-0000-0000-000000000000",
        "pci_bus_id": "00000000:18:00.0",
        "compute_capability": [9, 0],
    },
    {
        "name": "NVIDIA H100 80GB HBM3",
        "uuid": "GPU-bbbbbbbb-1111-1111-1111-111111111111",
        "pci_bus_id": "00000000:2A:00.0",
        "compute_capability": [9, 0],
    },
]

JOB_ENV_VARS = (
    "SLURM_JOB_ID",
    "SLURM_JOB_NAME",
    "SLURM_PROCID",
    "SLURM_LOCALID",
    "SLURM_NTASKS",
    "SLURMD_NODENAME",
    "SLURM_RESTART_COUNT",
    "TORCHELASTIC_RUN_ID",
    "TORCHELASTIC_RESTART_COUNT",
    "RANK",
    "LOCAL_RANK",
    "WORLD_SIZE",
    "NODE_NAME",
    "KUBERNETES_NODE_NAME",
    "KUBERNETES_SERVICE_HOST",
    "POD_NAME",
    "POD_NAMESPACE",
    "CUDA_VISIBLE_DEVICES",
    "SENTRY_CUDA_COREDUMPS",
    "CUDA_COREDUMP_FILE",
    "CUDA_ENABLE_COREDUMP_ON_EXCEPTION",
    "CUDA_COREDUMP_GENERATION_FLAGS",
    "SENTRY_CUDA_COREDUMP_ARMED",
)


@pytest.fixture
def gpu_env(monkeypatch, uninstall_integration):
    """A node with two fake H100s, and no job, scheduler or coredump variables."""
    for name in JOB_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FAKE_NVML_DEVICES", json.dumps(DEVICES))
    monkeypatch.setattr(pytorch, "pynvml", fake_pynvml)
    uninstall_integration(PyTorchIntegration.identifier)
    return monkeypatch


def capture_exception(exc):
    try:
        raise exc
    except Exception:
        sentry_sdk.capture_exception()


ILLEGAL_ADDRESS = "CUDA error: an illegal memory access was encountered\nCUDA kernel errors might be asynchronously reported at some other API call, so the stacktrace below might be incorrect."
ILLEGAL_INSTRUCTION = "CUDA error: an illegal instruction was encountered\nCompile with `TORCH_USE_CUDA_DSA` to enable device-side assertions."


def _wrapped(exc):
    try:
        raise exc
    except RuntimeError as e:
        try:
            raise ValueError("training step failed") from e
        except ValueError as wrapper:
            return wrapper


@pytest.mark.parametrize(
    "exc, code, name",
    [
        (
            fake_torch.AcceleratorError(ILLEGAL_ADDRESS, 700),
            700,
            "cudaErrorIllegalAddress",
        ),
        # PyTorch < 2.8 raises a plain RuntimeError without an error code.
        (RuntimeError(ILLEGAL_INSTRUCTION), 715, "cudaErrorIllegalInstruction"),
        (
            RuntimeError(
                "Triton Error [CUDA]: an illegal memory access was encountered"
            ),
            700,
            "cudaErrorIllegalAddress",
        ),
        (
            _wrapped(fake_torch.AcceleratorError(ILLEGAL_ADDRESS, 700)),
            700,
            "cudaErrorIllegalAddress",
        ),
    ],
)
def test_cuda_error(sentry_init, capture_events, gpu_env, exc, code, name):
    gpu_env.setenv("TORCHELASTIC_RUN_ID", "run-42")
    gpu_env.setenv("RANK", "3")
    gpu_env.setenv("LOCAL_RANK", "1")
    gpu_env.setenv("WORLD_SIZE", "16")
    gpu_env.setenv("NODE_NAME", "gpu-node-17")
    gpu_env.setitem(sys.modules, "torch", fake_torch)

    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(exc)

    (event,) = events
    assert event["level"] == "fatal"
    assert event["fingerprint"] == ["cuda", str(code)]
    assert event["tags"] == {
        "cuda.error_code": str(code),
        "cuda.error": name,
        "gpu.uuid": "GPU-bbbbbbbb-1111-1111-1111-111111111111",
        "node": "gpu-node-17",
        "job.id": "run-42",
        "rank": "3",
        "local_rank": "1",
        "process.pid": str(os.getpid()),
    }
    assert event["contexts"]["gpu"] == {
        "name": "NVIDIA H100 80GB HBM3",
        "vendor_name": "NVIDIA",
        "vendor_id": "0x10de",
        "id": "0x2206",
        "api_type": "CUDA",
        "uuid": "GPU-bbbbbbbb-1111-1111-1111-111111111111",
        "pci_bus_id": "00000000:2A:00.0",
        "driver_version": "580.95.05",
        "compute_capability": "9.0",
        "memory_size": 10240,
        "cuda_driver_version": "13.0",
        "cuda_runtime_version": "13.0",
    }
    assert event["contexts"]["job"] == {
        "scheduler": "torchelastic",
        "id": "run-42",
        "rank": 3,
        "local_rank": 1,
        "world_size": 16,
        "node": "gpu-node-17",
    }
    assert event["contexts"]["process"] == {"pid": os.getpid()}
    assert event["exception"]["values"][-1]["stacktrace"]["frames"]


def test_other_errors_keep_their_grouping(sentry_init, capture_events, gpu_env):
    gpu_env.setenv("LOCAL_RANK", "0")
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(RuntimeError("Expected all tensors to be on the same device"))
    capture_exception(ValueError("bad batch"))

    for event in events:
        assert "fingerprint" not in event
        assert event["level"] == "error"
        assert "cuda.error_code" not in event["tags"]
        assert event["tags"]["gpu.uuid"] == DEVICES[0]["uuid"]
        assert event["contexts"]["gpu"]["name"] == "NVIDIA H100 80GB HBM3"


def test_unknown_cuda_error_groups_on_message(sentry_init, capture_events, gpu_env):
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(RuntimeError("CUDA error: out of memory"))

    (event,) = events
    assert event["fingerprint"] == ["cuda", "out of memory"]
    assert event["tags"]["cuda.error_code"] == "unknown"
    assert event["level"] == "error"


def test_user_fingerprint_wins(sentry_init, capture_events, gpu_env):
    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = ["my-rule"]
        capture_exception(fake_torch.AcceleratorError(ILLEGAL_ADDRESS, 700))

    (event,) = events
    assert event["fingerprint"] == ["my-rule"]
    assert event["tags"]["cuda.error_code"] == "700"


@pytest.mark.parametrize(
    "env, uuid",
    [
        ({"LOCAL_RANK": "1"}, DEVICES[1]["uuid"]),
        ({"SLURM_LOCALID": "1"}, DEVICES[1]["uuid"]),
        ({"CUDA_VISIBLE_DEVICES": "1,0", "LOCAL_RANK": "1"}, DEVICES[0]["uuid"]),
        ({"CUDA_VISIBLE_DEVICES": DEVICES[1]["uuid"]}, DEVICES[1]["uuid"]),
        # Each rank sees only its own GPU, or all share one.
        ({"CUDA_VISIBLE_DEVICES": "1", "LOCAL_RANK": "1"}, DEVICES[1]["uuid"]),
        # Two visible GPUs, and nothing says which is in use.
        ({}, None),
        ({"LOCAL_RANK": "3"}, None),
        ({"CUDA_VISIBLE_DEVICES": ""}, None),
        ({"CUDA_VISIBLE_DEVICES": "GPU-cccccccc-2222-2222-2222-222222222222"}, None),
    ],
)
def test_gpu_in_use(sentry_init, capture_events, gpu_env, env, uuid):
    for name, value in env.items():
        gpu_env.setenv(name, value)

    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(fake_torch.AcceleratorError(ILLEGAL_ADDRESS, 700))

    (event,) = events
    assert event["tags"].get("gpu.uuid") == uuid
    if uuid is not None:
        assert event["contexts"]["gpu"]["uuid"] == uuid
    else:
        assert event["contexts"]["gpu"] == {
            "vendor_name": "NVIDIA",
            "api_type": "CUDA",
            "driver_version": "580.95.05",
            "cuda_driver_version": "13.0",
        }


@pytest.mark.parametrize("nvml", ["not_installed", "no_driver"])
def test_without_nvml(sentry_init, capture_events, gpu_env, nvml):
    if nvml == "not_installed":
        gpu_env.setattr(pytorch, "pynvml", None)
    else:
        gpu_env.setenv("FAKE_NVML_FAIL", "1")

    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(fake_torch.AcceleratorError(ILLEGAL_ADDRESS, 700))

    (event,) = events
    assert "gpu.uuid" not in event["tags"]
    assert "gpu" not in event["contexts"]
    assert event["fingerprint"] == ["cuda", "700"]


@pytest.mark.parametrize(
    "env, job, tags",
    [
        (
            {
                "SLURM_JOB_ID": "991",
                "SLURM_JOB_NAME": "pretrain",
                "SLURM_PROCID": "5",
                "SLURM_LOCALID": "1",
                "SLURM_NTASKS": "8",
                "SLURMD_NODENAME": "dgx-07",
            },
            {
                "scheduler": "slurm",
                "id": "991",
                "name": "pretrain",
                "rank": 5,
                "local_rank": 1,
                "world_size": 8,
                "node": "dgx-07",
            },
            {"job.id": "991", "rank": "5", "local_rank": "1", "node": "dgx-07"},
        ),
        (
            # torchrun's default run id is "none"; it isn't a job id.
            {
                "TORCHELASTIC_RUN_ID": "none",
                "RANK": "0",
                "LOCAL_RANK": "0",
                "WORLD_SIZE": "1",
                "NODE_NAME": "n1",
            },
            {"rank": 0, "local_rank": 0, "world_size": 1, "node": "n1"},
            {"rank": "0", "local_rank": "0", "node": "n1"},
        ),
        (
            {
                "KUBERNETES_SERVICE_HOST": "10.0.0.1",
                "NODE_NAME": "gke-pool-a-1",
                "POD_NAME": "trainer-0",
                "POD_NAMESPACE": "ml",
                "RANK": "2",
            },
            {
                "scheduler": "kubernetes",
                "rank": 2,
                "node": "gke-pool-a-1",
                "pod": "trainer-0",
                "namespace": "ml",
            },
            {"rank": "2", "node": "gke-pool-a-1"},
        ),
    ],
)
def test_job_context(sentry_init, capture_events, gpu_env, env, job, tags):
    gpu_env.setattr(pytorch, "pynvml", None)
    for name, value in env.items():
        gpu_env.setenv(name, value)

    sentry_init(integrations=[PyTorchIntegration()])
    events = capture_events()

    capture_exception(ValueError("x"))

    (event,) = events
    assert event["contexts"]["job"] == job
    assert event["tags"] == dict(tags, **{"process.pid": str(os.getpid())})


# Coredump arming changes the process environment and starts a watcher that
# outlives the process, so these tests run a small app in a subprocess. The app
# plays the driver's part: it writes the dump where CUDA_COREDUMP_FILE says,
# then aborts.
APP = '''
import gzip, json, os, resource, signal, socket, subprocess, sys, time

# Dumps are Linux-only; the stand-in driver below works on any platform.
sys.platform = "linux"
# As a launcher does that changes sys.path at runtime.
sys.path[:0] = os.environ["TEST_SYS_PATH"].split(os.pathsep)
if os.environ.get("TEST_EUID"):
    os.geteuid = lambda: int(os.environ["TEST_EUID"])
if os.environ.get("TEST_CLOCK_OFFSET"):
    real_time = time.time
    time.time = lambda: real_time() + int(os.environ["TEST_CLOCK_OFFSET"])

import sentry_sdk
from sentry_sdk.integrations.pytorch import PyTorchIntegration
import torch
import torch.autograd.profiler  # real torch imports it on `import torch`

if os.environ.get("TEST_CORE_LIMIT"):
    hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
    resource.setrlimit(resource.RLIMIT_CORE, (int(os.environ["TEST_CORE_LIMIT"]), hard))

sentry_sdk.init(
    dsn=os.environ["TEST_DSN"],
    release="trainer@1.0",
    before_send=(lambda event, hint: event) if os.environ.get("TEST_BEFORE_SEND") else None,
    integrations=[PyTorchIntegration(**json.loads(os.environ["TEST_OPTIONS"]))],
)
print(json.dumps({
    "pid": os.getpid(),
    "hostname": socket.gethostname(),
    "env": {k: v for k, v in os.environ.items() if k.startswith("CUDA_")},
    "rlimit_core": resource.getrlimit(resource.RLIMIT_CORE)[0],
}), flush=True)

os.chdir(os.environ.get("TEST_CHDIR", "."))

# Set after init(), as most apps do.
if os.environ.get("TEST_SCOPE"):
    sentry_sdk.set_user({"id": "alice"})
    sentry_sdk.set_tag("scenario", "e2e")
    sentry_sdk.set_context("run", {"step": 7})
    sentry_sdk.set_context("mesh", {(0, 1): "not a JSON key"})
    if os.environ["TEST_SCOPE"] == "error_event":
        sentry_sdk.capture_message("loss is NaN", level="error")
    else:
        time.sleep(1)

action = os.environ["TEST_ACTION"]
if action == "raise":
    raise torch.AcceleratorError(
        "CUDA error: an illegal memory access was encountered", 700
    )
if action == "wait":
    if os.fork() == 0:
        os._exit(0)
    signal.alarm(10)
    try:
        while True:
            os.wait()
    except ChildProcessError:
        pass
if action == "signals":
    signal.signal(signal.SIGALRM, lambda *args: sentry_sdk.set_tag("signal", "yes"))
    signal.setitimer(signal.ITIMER_REAL, 0.0001, 0.0001)
    for step in range(20000):
        sentry_sdk.set_tag("step", step)
    signal.setitimer(signal.ITIMER_REAL, 0)
CRASH_WITHOUT_SDK = """
import os
path = os.environ["CUDA_COREDUMP_FILE"].replace(
    "%h", os.environ["TEST_PARENT_HOST"]
).replace("%p", str(os.getpid()))
with open(path, "wb") as f:
    f.write(b"dump of a child")
os.abort()
"""

def child(how, env):
    if how == "fork":
        pid = os.fork()
        if pid == 0:
            os.environ.update(env)
            exec(CRASH_WITHOUT_SDK)
        os.waitpid(pid, 0)
        return pid
    args = [sys.executable, "-c", CRASH_WITHOUT_SDK]
    if how.startswith("init"):
        args = [sys.executable, sys.argv[0]]
        env["TEST_ACTION"] = how.split("_", 1)[1]
    if how == "orphan":
        # Crashes after this process, which armed it, is gone.
        args[2] = "import time; time.sleep(3)" + CRASH_WITHOUT_SDK
    # Whoever runs this app waits until nobody has its output open.
    out = subprocess.DEVNULL if how == "orphan" else None
    proc = subprocess.Popen(
        args, env=dict(os.environ, **env), stdout=out, stderr=out
    )
    if how != "orphan":
        proc.wait()
    return proc.pid

if action.startswith("child:"):
    print(json.dumps({"child": child(action.split(":")[1], dict(
        json.loads(os.environ.get("TEST_CHILD_ENV", "{}")),
        TEST_PARENT_HOST=socket.gethostname(),
    ))}), flush=True)
    # The parent lives on until the test says otherwise.
    deadline = time.time() + 30
    while time.time() < deadline and "orphan" not in action:
        if os.path.exists(os.environ["TEST_PARENT_MAY_EXIT"]):
            break
        time.sleep(0.1)
if action == "crash":
    path = os.environ["CUDA_COREDUMP_FILE"].replace(
        "%h", socket.gethostname()
    ).replace("%p", str(os.getpid()))
    data = b"\\x7fELF" + os.urandom(64 * 1024)
    data += b"\\0" * (int(os.environ.get("TEST_DUMP_SIZE", 0)) - len(data))
    if "gzip_compress" in os.environ["CUDA_COREDUMP_GENERATION_FLAGS"]:
        path += ".gz"
        with gzip.open(path, "wb") as f:
            f.write(data)
    else:
        with open(path, "wb") as f:
            f.write(data)
    with open(os.environ["TEST_DUMP_COPY"], "wb") as f:
        f.write(data)
    # Somebody else who can write to the dump directory is up to something.
    secret = os.environ.get("TEST_SECRET")
    trick = os.environ.get("TEST_TRICK")
    if trick in ("symlink", "hardlink"):
        os.unlink(path)
        {"symlink": os.symlink, "hardlink": os.link}[trick](secret, path)
    elif trick == "sent_symlink":
        os.symlink(secret + ".new", path + ".sent")
    # The node agent got to the dump first.
    if os.environ.get("TEST_PRECLAIM") == "uploading":
        os.rename(path, path + ".uploading")
    elif os.environ.get("TEST_PRECLAIM") == "sent":
        open(path + ".sent", "w").close()
    os.abort()
'''


class EnvelopeServer:
    def __init__(self, server, project):
        self.server = server
        self.path = "/api/%s/envelope/" % project
        self.dsn = "http://publickey@%s/%s" % (
            server.url[len("http://") :],
            project,
        )

    @property
    def envelopes(self):
        return [c.envelope for c in self.server.captured if c.path == self.path]

    def wait_for(self, count, timeout=30):
        deadline = time.time() + timeout
        while len(self.envelopes) < count and time.time() < deadline:
            time.sleep(0.1)
        return self.envelopes


@pytest.fixture(scope="module")
def started_server(wsgi_capturing_server):
    class Server(type(wsgi_capturing_server)):
        upload_status = "201 Created"
        upload_off = False

        def __call__(self, environ, start_response):
            if environ["PATH_INFO"].endswith("/upload/"):
                bad = "HTTP_TUS_RESUMABLE" not in environ and not self.upload_off
                start_response(
                    "412 Precondition Failed" if bad else self.upload_status, []
                )
                return [b""]
            return super().__call__(environ, start_response)

    wsgi_capturing_server.__class__ = Server
    wsgi_capturing_server.start()
    yield wsgi_capturing_server
    wsgi_capturing_server.stop()


# The server outlives a test. A project per test keeps late envelopes apart.
projects = itertools.count(1)


@pytest.fixture
def envelope_server(started_server):
    started_server.respond_with(code=200)
    return EnvelopeServer(started_server, next(projects))


@pytest.fixture
def run_app(tmp_path, envelope_server):
    app = tmp_path / "app.py"
    app.write_text(APP)
    dump_dir = tmp_path / "dumps"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    # Not on the app's sys.path, so the watcher mustn't import it either.
    (cwd / "random.py").write_text("raise SystemExit()")

    def inner(action, options=None, env=None, args=()):
        options = dict({"cuda_coredump_dir": str(dump_dir)}, **(options or {}))
        inner.envelopes_while_parent_lived = []
        child_env = {
            k: v
            for k, v in os.environ.items()
            if k not in JOB_ENV_VARS
            and k != "CUDA_INJECTION64_PATH"
            and not k.startswith("NSYS_")
        }
        child_env.update(
            TEST_PARENT_MAY_EXIT=str(tmp_path / "parent-may-exit"),
            # The stand-ins for torch and pynvml, and this checkout's sentry_sdk.
            TEST_SYS_PATH=os.pathsep.join(
                [
                    FAKE_MODULES,
                    os.path.dirname(os.path.dirname(os.path.dirname(pytorch.__file__))),
                ]
            ),
            PYTHONPATH=(env or {}).get("TEST_PYTHONPATH", ""),
            FAKE_NVML_DEVICES=json.dumps(DEVICES[:1]),
            TEST_ACTION=action,
            TEST_DSN=envelope_server.dsn,
            TEST_OPTIONS=json.dumps(options),
            TEST_DUMP_COPY=str(tmp_path / "dump-written-by-driver"),
            **(env or {}),
        )
        if action.startswith("child:") and "orphan" not in action:
            # Let the parent go once the child's dump has been handled, or not.
            threading.Thread(
                target=lambda: (
                    envelope_server.wait_for(1, timeout=12),
                    inner.envelopes_while_parent_lived.extend(
                        envelope_server.envelopes
                    ),
                    (tmp_path / "parent-may-exit").write_text(""),
                ),
                daemon=True,
            ).start()
        proc = subprocess.run(
            [sys.executable, str(app), *args],
            env=child_env,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=60,
        )
        return proc, json.loads(proc.stdout.splitlines()[0])

    inner.dump_dir = dump_dir
    inner.dump_copy = tmp_path / "dump-written-by-driver"
    return inner


def dump_name(started):
    """The dump's name, as the driver expands CUDA_COREDUMP_FILE."""
    return (
        os.path.basename(started["env"]["CUDA_COREDUMP_FILE"])
        .replace("%h", started["hostname"])
        .replace("%p", str(started["pid"]))
    )


ARMED_FLAGS = (
    "skip_nonrelocated_elf_images,skip_global_memory,skip_shared_memory,"
    "skip_local_memory,skip_constbank_memory"
)


@pytest.mark.parametrize(
    "driver, flags, dump_size, sent_gzipped",
    [
        ("580.95.05", ARMED_FLAGS, 0, False),
        # Big raw dumps are gzipped before upload.
        ("580.95.05", ARMED_FLAGS, 17 * 1024 * 1024, True),
        # R590+ compresses in the driver and writes <path>.gz.
        ("620.70.10", ARMED_FLAGS + ",gzip_compress", 0, True),
    ],
)
def test_coredump_uploaded_after_crash(
    run_app, envelope_server, driver, flags, dump_size, sent_gzipped
):
    proc, started = run_app(
        "crash",
        {"cuda_coredumps": "always"},
        {"FAKE_NVML_DRIVER": driver, "TEST_DUMP_SIZE": str(dump_size)},
    )
    assert proc.returncode != 0  # aborted

    dump_file = started["env"].pop("CUDA_COREDUMP_FILE")
    assert started["env"] == {
        "CUDA_ENABLE_COREDUMP_ON_EXCEPTION": "1",
        "CUDA_COREDUMP_GENERATION_FLAGS": flags,
    }
    assert os.path.dirname(dump_file) == str(run_app.dump_dir)
    assert re.match(
        r"^%h\.%p\.\d{10}-[0-9a-f]{6}\.nvcudmp$", os.path.basename(dump_file)
    )
    started["env"]["CUDA_COREDUMP_FILE"] = dump_file
    name = dump_name(started)

    (envelope,) = envelope_server.wait_for(1)
    event_item, attachment = envelope.items
    event = event_item.payload.json
    assert event["level"] == "fatal"
    assert event["release"] == "trainer@1.0"
    assert event["fingerprint"] == ["cuda", "coredump"]
    assert event["exception"]["values"][0]["type"] == "CUDACoredump"
    assert event["tags"]["cuda.coredump"] == "uploaded"
    assert event["tags"]["cuda.coredump.armed"] == "always"
    assert event["tags"]["gpu.uuid"] == DEVICES[0]["uuid"]
    assert event["contexts"]["gpu"]["driver_version"] == driver
    assert event["tags"]["process.pid"] == str(started["pid"])
    assert event["contexts"]["process"] == {"pid": started["pid"]}

    assert attachment.headers["type"] == "attachment"
    assert attachment.headers["attachment_type"] == "event.nv_cudadump"
    payload = attachment.payload.bytes
    if sent_gzipped:
        assert attachment.headers["content_type"] == "application/gzip"
        assert attachment.headers["filename"] == name + ".gz"
        payload = gzip.decompress(payload)
    else:
        assert attachment.headers["content_type"] == "application/octet-stream"
        assert attachment.headers["filename"] == name
    assert payload == run_app.dump_copy.read_bytes()
    assert event["contexts"]["cuda_coredump"]["gzip"] is sent_gzipped

    # Relay accepted it: the dump stays, marked as sent, with its sidecar.
    dump = name + (".gz" if "gzip" in flags else "")
    assert event["event_id"] == uuid.uuid5(uuid.NAMESPACE_URL, dump).hex
    sent = run_app.dump_dir / (dump + ".sent")
    wait_until(sent.exists)
    assert sorted(os.listdir(str(run_app.dump_dir))) == sorted(
        [dump, dump + ".sent", name + ".json"]
    )


def wait_until(condition, timeout=15):
    deadline = time.time() + timeout
    while not condition() and time.time() < deadline:
        time.sleep(0.1)
    assert condition()


def test_unconfirmed_upload_keeps_dump_unsent(run_app, envelope_server):
    envelope_server.server.respond_with(code=500)

    _, started = run_app("crash", {"cuda_coredumps": "always"})

    envelope_server.wait_for(1)
    dump = run_app.dump_dir / dump_name(started)
    # The claim is released, and the dump is left for the node agent.
    wait_until(dump.exists)
    time.sleep(1)
    assert sorted(os.listdir(str(run_app.dump_dir))) == sorted(
        [dump.name, dump.name + ".json"]
    )


@pytest.mark.parametrize(
    "status, off, sent, marked",
    [
        ("403 Forbidden", False, 0, False),
        ("503 Service Unavailable", False, 1, False),  # still looking it up
        ("503 Service Unavailable", True, 1, True),  # can't tell
        ("404 Not Found", True, 1, True),
    ],
)
def test_key_not_accepted(
    run_app, envelope_server, monkeypatch, status, off, sent, marked
):
    monkeypatch.setattr(envelope_server.server, "upload_status", status)
    monkeypatch.setattr(envelope_server.server, "upload_off", off)

    _, started = run_app("crash", {"cuda_coredumps": "always"})

    envelope_server.wait_for(sent)
    dump = run_app.dump_dir / dump_name(started)
    marker = run_app.dump_dir / (dump.name + ".sent")
    if marked:
        wait_until(marker.exists)
    time.sleep(3)
    assert dump.exists()
    assert marker.exists() is marked
    assert len(envelope_server.envelopes) == sent


# Runs in the watcher: was the dump marked as sent when its claim was released?
RECORD_RELEASE = """
import os

real_rename = os.rename

def rename(src, dst):
    if src.endswith(".uploading"):
        with open(os.environ["TEST_RELEASED"], "w") as f:
            f.write(str(os.path.exists(dst + ".sent")))
    real_rename(src, dst)

os.rename = rename
"""


def test_dump_is_marked_as_sent_before_its_claim_is_released(run_app, tmp_path):
    (tmp_path / "sitecustomize.py").write_text(RECORD_RELEASE)
    released = tmp_path / "released"

    run_app(
        "crash",
        {"cuda_coredumps": "always"},
        {"TEST_PYTHONPATH": str(tmp_path), "TEST_RELEASED": str(released)},
    )

    wait_until(lambda: released.exists() and released.read_text())
    assert released.read_text() == "True"


@pytest.mark.parametrize("preclaim", ["uploading", "sent"])
def test_dump_claimed_by_node_agent_is_not_sent_again(
    run_app, envelope_server, preclaim
):
    _, started = run_app(
        "crash", {"cuda_coredumps": "always"}, {"TEST_PRECLAIM": preclaim}
    )

    time.sleep(3)
    assert envelope_server.envelopes == []
    dump = dump_name(started)
    expected = (
        [dump + ".uploading"] if preclaim == "uploading" else [dump, dump + ".sent"]
    )
    assert sorted(os.listdir(str(run_app.dump_dir))) == sorted(
        expected + [dump + ".json"]
    )


def old_dump(n, claimed=False):
    return "pod-%d.1.17000000%02d-abcdef.nvcudmp%s" % (
        n,
        n,
        ".uploading" if claimed else "",
    )


@pytest.mark.parametrize(
    "options, clock_offset, remaining",
    [
        # Room for the new dump means keeping 2 old ones. Sent ones go first, then
        # the oldest. A claim is as old as the rename, not as the dump.
        ({"cuda_coredump_keep": 3}, 1800, [old_dump(6), old_dump(7, claimed=True)]),
        # 1 KiB each, 3.5 KiB allowed.
        (
            {"cuda_coredump_keep_bytes": 3584},
            1800,
            [old_dump(3), old_dump(6), old_dump(7, claimed=True)],
        ),
        # The claim was left behind by an uploader that died.
        ({"cuda_coredump_keep": 3}, 7200, [old_dump(3), old_dump(6)]),
        # Other ranks just wrote these, and nobody sent them yet.
        (
            {"cuda_coredump_keep": 3},
            0,
            [old_dump(n) for n in (0, 1, 2, 3, 6)] + [old_dump(7, claimed=True)],
        ),
        # A week later, the sidecar that never got a dump goes too.
        ({}, 8 * 24 * 3600, [old_dump(n) for n in (1, 2, 3, 6)]),
    ],
)
def test_old_dumps_are_capped(run_app, options, clock_offset, remaining):
    dump_dir = run_app.dump_dir
    dump_dir.mkdir()
    now = time.time()
    names = [old_dump(7, claimed=True)] + [old_dump(n) for n in range(7)]
    for position, name in enumerate(names):
        path = dump_dir / name
        path.write_bytes(b"\0" * 1024)
        (dump_dir / (name.replace(".uploading", "") + ".json")).write_text("{}")
        # ctime can't be set, so the app's clock runs ahead instead.
        mtime = now - 7200 + position
        os.utime(str(path), (mtime, mtime))
    for n in (4, 5):
        (dump_dir / (old_dump(n) + ".sent")).write_text("{}")
    without_dump = old_dump(8) + ".json"
    (dump_dir / without_dump).write_text("{}")

    _, started = run_app(
        "exit",
        dict({"cuda_coredumps": "always"}, **options),
        {"TEST_CLOCK_OFFSET": str(clock_offset)},
    )

    files = os.listdir(str(dump_dir))
    assert (without_dump in files) is (clock_offset < 7 * 24 * 3600)
    assert sorted(
        name for name in files if not name.endswith((".json", ".sent"))
    ) == sorted(remaining)
    # Sidecars and .sent markers go with their dumps.
    assert sorted(
        name
        for name in files
        if name.endswith(".json")
        and name not in (dump_name(started) + ".json", without_dump)
    ) == sorted(name.replace(".uploading", "") + ".json" for name in remaining)
    assert [name for name in files if name.endswith(".sent")] == []


@pytest.mark.parametrize("when", ["debounced", "error_event"])
def test_dump_event_carries_what_the_process_had(run_app, envelope_server, when):
    _, started = run_app(
        "crash",
        {"cuda_coredumps": "always"},
        {
            "TEST_SCOPE": when,
            "TORCHELASTIC_RUN_ID": "job-9",
            "RANK": "3",
            "LOCAL_RANK": "0",
        },
    )

    def dump_events():
        return [
            e.get_event()
            for e in envelope_server.envelopes
            if "cuda.coredump" in e.get_event()["tags"]
        ]

    # The error event itself may die with the process, before it's sent.
    wait_until(dump_events)
    (dump_event,) = dump_events()
    expected_tags = {
        "scenario": "e2e",
        "process.pid": str(started["pid"]),
        "gpu.uuid": DEVICES[0]["uuid"],
        "job.id": "job-9",
        "rank": "3",
        "local_rank": "0",
    }
    assert dump_event["user"] == {"id": "alice"}
    assert dump_event["tags"].items() >= expected_tags.items()
    assert dump_event["contexts"]["run"] == {"step": 7}
    assert dump_event["contexts"]["process"] == {"pid": started["pid"]}

    # The node agent reads the same from the sidecar.
    sidecar = json.loads(
        (run_app.dump_dir / (dump_name(started) + ".json")).read_text()
    )
    assert sidecar["user"] == {"id": "alice"}
    assert sidecar["tags"].items() >= expected_tags.items()
    assert (
        dump_event["contexts"]["trace"]["trace_id"]
        == sidecar["contexts"]["trace"]["trace_id"]
    )


def test_dump_event_without_scope_if_before_send_could_filter_it(
    run_app, envelope_server
):
    run_app(
        "crash",
        {"cuda_coredumps": "always"},
        {"TEST_SCOPE": "debounced", "TEST_BEFORE_SEND": "1"},
    )

    (envelope,) = envelope_server.wait_for(1)
    event = envelope.get_event()
    assert event["tags"]["gpu.uuid"] == DEVICES[0]["uuid"]
    assert "scenario" not in event["tags"]
    assert "user" not in event
    assert "run" not in event["contexts"]


def test_scope_changes_in_a_signal_handler(run_app):
    proc, _ = run_app("signals", {"cuda_coredumps": "always"})

    assert proc.returncode == 0, proc.stderr


def test_coredumps_on_repeat(run_app, envelope_server):
    options = {"cuda_coredumps": "on_repeat"}
    env = {"RANK": "1"}
    args = ["--token=secret", "x" * 300]

    # First failure: not armed, so Python sees the error, and a marker is left.
    proc, started = run_app("raise", options, env, args)
    assert "AcceleratorError" in proc.stderr
    assert started["env"] == {}
    (envelope,) = envelope_server.wait_for(1)
    assert envelope.get_event()["fingerprint"] == ["cuda", "700"]
    (marker,) = (run_app.dump_dir / ("markers-%d" % os.geteuid())).iterdir()
    assert json.loads(marker.read_text())["error_code"] == 700
    assert "secret" not in marker.name

    # Other ranks of the job aren't armed by it.
    _, started = run_app("exit", options, {"RANK": "0"}, args)
    assert started["env"] == {}

    # The restarted run is armed, and its dump is uploaded.
    _, started = run_app("crash", options, env, args)
    assert started["env"]["CUDA_ENABLE_COREDUMP_ON_EXCEPTION"] == "1"
    _, envelope = envelope_server.wait_for(2)
    event = envelope.get_event()
    assert event["tags"]["cuda.coredump.armed"] == "on_repeat"
    assert event["tags"]["cuda.previous_error_code"] == "700"
    assert event["tags"]["rank"] == "1"

    wait_until(lambda: not marker.exists())

    # With the dump sent, the next run is unarmed again.
    _, started = run_app("exit", options, env, args)
    assert started["env"] == {}


@pytest.mark.parametrize(
    "options, env, armed",
    [
        ({}, {}, False),
        ({"cuda_coredumps": "sampled"}, {"RANK": "8", "WORLD_SIZE": "16"}, True),
        ({"cuda_coredumps": "sampled"}, {"RANK": "3", "WORLD_SIZE": "16"}, False),
        # A small job's rank 0 isn't always picked.
        (
            {"cuda_coredumps": "sampled", "cuda_coredump_sample_rate": 1e-9},
            {"RANK": "0", "WORLD_SIZE": "1"},
            False,
        ),
        # The scheduler can arm a job without a code change...
        ({}, {"SENTRY_CUDA_COREDUMPS": "on"}, True),
        # ...or disarm it.
        ({"cuda_coredumps": "always"}, {"SENTRY_CUDA_COREDUMPS": "off"}, False),
        # The user manages dumps themselves.
        (
            {"cuda_coredumps": "always"},
            {"CUDA_COREDUMP_FILE": "/scratch/core.%p"},
            False,
        ),
        # Too late: the CUDA context already exists.
        ({"cuda_coredumps": "always"}, {"FAKE_TORCH_CUDA_INITIALIZED": "1"}, False),
        # No previous failure.
        ({"cuda_coredumps": "on_repeat"}, {}, False),
        # CUPTI is active and the driver (CUDA 13.0) can't dump alongside it.
        (
            {"cuda_coredumps": "always"},
            {"CUDA_INJECTION64_PATH": "/opt/nsight/libToolsInjection64.so"},
            False,
        ),
        ({"cuda_coredumps": "always"}, {"NSYS_PROFILING_SESSION_ID": "7"}, False),
        ({"cuda_coredumps": "always"}, {"FAKE_TORCH_PROFILER": "1"}, False),
        # From CUDA 13.5 on, both in the driver and in torch's runtime, it can.
        (
            {"cuda_coredumps": "always"},
            {
                "FAKE_TORCH_PROFILER": "1",
                "FAKE_NVML_CUDA_DRIVER": "13050",
                "FAKE_TORCH_CUDA": "13.5",
            },
            True,
        ),
        (
            {"cuda_coredumps": "always"},
            {"FAKE_TORCH_PROFILER": "1", "FAKE_NVML_CUDA_DRIVER": "13050"},
            False,
        ),
    ],
)
def test_when_coredumps_are_armed(run_app, options, env, armed):
    proc, started = run_app("exit", options, env)
    assert proc.returncode == 0, proc.stderr

    assert ("CUDA_ENABLE_COREDUMP_ON_EXCEPTION" in started["env"]) is armed
    if not armed:
        assert started["env"] == {k: v for k, v in env.items() if k.startswith("CUDA_")}


@pytest.mark.parametrize("cpu_core, limit", [(False, 1), (True, 4096)])
def test_cpu_core_limit(run_app, cpu_core, limit):
    _, started = run_app(
        "exit",
        {"cuda_coredumps": "always", "cuda_coredump_cpu_core": cpu_core},
        {"TEST_CORE_LIMIT": "4096"},
    )

    assert started["rlimit_core"] == limit


def mode(path):
    return stat.S_IMODE(os.lstat(str(path)).st_mode)


def test_default_dump_dir_is_private(run_app, envelope_server, tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir(0o700)
    env = {"TMPDIR": str(tmp), "TORCHELASTIC_RUN_ID": "job-7"}
    dump_dir = tmp / ("sentry-cuda-%d" % os.geteuid())

    # The marker, left by the first failure.
    run_app("raise", {"cuda_coredump_dir": None, "cuda_coredumps": "on_repeat"}, env)
    (marker_dir,) = dump_dir.iterdir()
    (marker,) = marker_dir.iterdir()
    assert [mode(p) for p in (dump_dir, marker_dir, marker)] == [0o700, 0o700, 0o600]

    _, started = run_app(
        "crash", {"cuda_coredump_dir": None, "cuda_coredumps": "on_repeat"}, env
    )

    dump = dump_dir / dump_name(started)
    sent = dump_dir / (dump.name + ".sent")
    wait_until(sent.exists)
    assert mode(dump_dir) == 0o700
    assert mode(sent) == 0o600
    assert mode(dump_dir / (dump.name + ".json")) == 0o600


@pytest.mark.parametrize(
    "trap", ["symlink", "open_to_others", "other_owner", "no_sticky_bit"]
)
def test_default_dump_dir_that_cannot_be_trusted(run_app, tmp_path, trap):
    tmp = tmp_path / "tmp"
    tmp.mkdir(0o700)
    env = {"TMPDIR": str(tmp), "SENTRY_DEBUG": "1"}
    dump_dir = tmp / ("sentry-cuda-%d" % os.geteuid())
    if trap == "symlink":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir(0o700)
        dump_dir.symlink_to(elsewhere)
    elif trap == "open_to_others":
        dump_dir.mkdir()
        dump_dir.chmod(0o755)
    elif trap == "other_owner":
        # Somebody made it first, under this user's name.
        (tmp / ("sentry-cuda-%d" % (os.geteuid() + 1))).mkdir(0o700)
        env["TEST_EUID"] = str(os.geteuid() + 1)
    else:
        tmp.chmod(0o777)

    proc, started = run_app(
        "exit", {"cuda_coredump_dir": None, "cuda_coredumps": "always"}, env
    )

    assert started["env"] == {}
    assert "Not using the default CUDA coredump directory" in proc.stderr
    # A directory the user picked is their call.
    _, started = run_app("exit", {"cuda_coredumps": "always"}, env)
    assert "CUDA_COREDUMP_FILE" in started["env"]


@pytest.mark.parametrize("trick", ["symlink", "hardlink", "sent_symlink"])
def test_tricks_in_a_shared_dump_dir(run_app, envelope_server, tmp_path, trick):
    secret = tmp_path / "secret"
    secret.write_text("private key")

    _, started = run_app(
        "crash",
        {"cuda_coredumps": "always"},
        {"TEST_TRICK": trick, "TEST_SECRET": str(secret)},
    )

    dump = run_app.dump_dir / dump_name(started)
    if trick in ("symlink", "hardlink"):
        time.sleep(4)
        assert envelope_server.envelopes == []
        assert os.path.lexists(str(dump))  # the claim was released
    else:
        time.sleep(4)
        assert not (tmp_path / "secret.new").exists()
    assert secret.read_text() == "private key"


@pytest.mark.parametrize("how", ["exec", "fork"])
def test_dump_of_a_child_without_sdk(run_app, envelope_server, how):
    proc, started = run_app(
        "child:" + how,
        {"cuda_coredumps": "always"},
        {"RANK": "0", "LOCAL_RANK": "0", "TORCHELASTIC_RUN_ID": "job-7"},
    )
    child = json.loads(proc.stdout.splitlines()[1])["child"]

    # Sent while the parent was still running, not when it ended.
    (envelope,) = run_app.envelopes_while_parent_lived
    event = envelope.get_event()
    assert envelope.items[1].payload.bytes == b"dump of a child"
    assert event["tags"]["process.pid"] == str(child)
    assert event["contexts"]["process"] == {"pid": child, "parent_pid": started["pid"]}
    assert event["tags"]["job.id"] == "job-7"
    # The parent's rank and GPU aren't the child's; the driver is.
    assert not {"rank", "local_rank", "gpu.uuid"} & set(event["tags"])
    assert "uuid" not in event["contexts"]["gpu"]
    assert event["contexts"]["gpu"]["driver_version"] == "580.95.05"

    # The parent ended cleanly: only the child's files stay.
    name = dump_name(dict(started, pid=child))
    wait_until(
        lambda: (
            sorted(os.listdir(str(run_app.dump_dir)))
            == sorted([name, name + ".json", name + ".sent"])
        )
    )
    sidecar = json.loads((run_app.dump_dir / (name + ".json")).read_text())
    assert sidecar["pid"] == child
    # Not the parent's, which is from before the child started.
    assert sidecar["armed_at"] == (run_app.dump_dir / name).stat().st_mtime


def test_dump_of_a_child_that_outlives_its_parent(run_app, envelope_server):
    proc, _ = run_app("child:orphan", {"cuda_coredumps": "always"})
    child = json.loads(proc.stdout.splitlines()[1])["child"]
    assert envelope_server.envelopes == []

    (envelope,) = envelope_server.wait_for(1)
    assert envelope.get_event()["tags"]["process.pid"] == str(child)


def test_child_with_sdk_gets_its_own_watcher(run_app, envelope_server):
    # As mp.spawn does: the parent is armed, and so is the child, as rank 1.
    proc, started = run_app(
        "child:init_crash",
        {"cuda_coredumps": "always"},
        {
            "RANK": "0",
            "TEST_CHILD_ENV": json.dumps({"RANK": "1", "LOCAL_RANK": "0"}),
        },
    )
    child = json.loads(proc.stdout.splitlines()[1])
    assert child["env"]["CUDA_COREDUMP_FILE"] != started["env"]["CUDA_COREDUMP_FILE"]

    (envelope,) = run_app.envelopes_while_parent_lived
    event = envelope.get_event()
    # With a watcher of its own, its rank and GPU are known.
    assert event["tags"]["process.pid"] == str(child["pid"])
    assert event["tags"]["rank"] == "1"
    assert event["tags"]["gpu.uuid"] == DEVICES[0]["uuid"]
    time.sleep(3)
    assert len(envelope_server.envelopes) == 1


def test_child_with_dumps_off_reports_the_error_itself(run_app, envelope_server):
    proc, _ = run_app(
        "child:init_raise",
        {"cuda_coredumps": "always"},
        {"TEST_CHILD_ENV": json.dumps({"SENTRY_CUDA_COREDUMPS": "off"})},
    )

    child = json.loads(proc.stdout.splitlines()[1])
    assert child["env"] == {}
    (envelope,) = run_app.envelopes_while_parent_lived
    assert envelope.get_event()["fingerprint"] == ["cuda", "700"]


INIT_EVERYWHERE = """
import os, sys

with open(os.environ["TEST_STARTS"], "a") as f:
    f.write("x")
if os.path.getsize(os.environ["TEST_STARTS"]) < 5:
    sys.path[:0] = os.environ["TEST_SYS_PATH"].split(os.pathsep)
    sys.platform = "linux"
    import sentry_sdk
    from sentry_sdk.integrations.pytorch import PyTorchIntegration
    sentry_sdk.init(
        dsn=os.environ["TEST_DSN"],
        integrations=[PyTorchIntegration("always", os.environ["TEST_DUMP_DIR"])],
    )
"""


def test_watcher_does_not_start_another(run_app, envelope_server, tmp_path):
    (tmp_path / "sitecustomize.py").write_text(INIT_EVERYWHERE)
    starts = tmp_path / "starts"

    run_app(
        "crash",
        env={
            "TEST_PYTHONPATH": str(tmp_path),
            "TEST_STARTS": str(starts),
            "TEST_DUMP_DIR": str(run_app.dump_dir),
        },
    )

    envelope_server.wait_for(1)
    assert starts.read_text() == "xx"  # the app and its watcher


def test_app_can_wait_for_all_its_children(run_app):
    proc, started = run_app("wait", {"cuda_coredumps": "always"})

    assert "CUDA_COREDUMP_FILE" in started["env"]
    assert proc.returncode == 0, proc.stderr


def test_relative_dump_dir(run_app, envelope_server):
    run_app(
        "crash",
        {"cuda_coredumps": "always", "cuda_coredump_dir": "dumps"},
        {"TEST_CHDIR": "/"},
    )

    (envelope,) = envelope_server.wait_for(1)
    assert envelope.items[1].payload.bytes == run_app.dump_copy.read_bytes()
