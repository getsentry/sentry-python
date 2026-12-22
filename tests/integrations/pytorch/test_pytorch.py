import os
from typing import TYPE_CHECKING, Any, NamedTuple

import torch
from torch.distributed.launcher.api import LaunchConfig, elastic_launch

import sentry_sdk
from sentry_sdk.integrations.pytorch import PyTorchIntegration

if TYPE_CHECKING:
    from sentry_sdk._types import Event


class WorkerResult(NamedTuple):
    context: "dict[str, Any]"
    tags: "dict[str, str]"
    pid: int


def worker() -> "WorkerResult":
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
    return WorkerResult(
        context=event["contexts"]["torch"],
        tags=dict(event["tags"]),
        pid=os.getpid(),
    )


def test_torch_context() -> None:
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

    assert results[0].context == {
        "run_id": "run-42",
        "rank": 0,
        "local_rank": 0,
        "world_size": 2,
        "restart_count": 0,
    }
    assert results[0].tags == {
        "torch.run_id": "run-42",
        "torch.rank": "0",
        "torch.local_rank": "0",
        "process.pid": str(results[0].pid),
    }

    assert results[1].context == {
        "run_id": "run-42",
        "rank": 1,
        "local_rank": 1,
        "world_size": 2,
        "restart_count": 0,
    }
    assert results[1].tags == {
        "torch.run_id": "run-42",
        "torch.rank": "1",
        "torch.local_rank": "1",
        "process.pid": str(results[1].pid),
    }
