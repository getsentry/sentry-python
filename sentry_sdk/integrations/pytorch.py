import os
from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.integrations import Integration, _check_minimum_version
from sentry_sdk.scope import add_global_event_processor
from sentry_sdk.utils import package_version

if TYPE_CHECKING:
    from typing import Any, Optional

    from sentry_sdk._types import Event, Hint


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

            tags = event.setdefault("tags", {})
            tags["process.pid"] = str(os.getpid())

            context: "dict[str, Any]" = {}

            run_id = os.environ.get("TORCHELASTIC_RUN_ID")
            if run_id and run_id != "none":
                context["run_id"] = run_id
                tags["torch.run_id"] = run_id

            rank = os.environ.get("RANK")
            if rank is not None and rank.isdigit():
                context["rank"] = int(rank)
                tags["torch.rank"] = rank

            local_rank = os.environ.get("LOCAL_RANK")
            if local_rank is not None and local_rank.isdigit():
                context["local_rank"] = int(local_rank)
                tags["torch.local_rank"] = local_rank

            world_size = os.environ.get("WORLD_SIZE")
            if world_size is not None and world_size.isdigit():
                context["world_size"] = int(world_size)

            restart_count = os.environ.get("TORCHELASTIC_RESTART_COUNT")
            if restart_count is not None and restart_count.isdigit():
                context["restart_count"] = int(restart_count)

            if context:
                event.setdefault("contexts", {})["torch"] = context

            return event
