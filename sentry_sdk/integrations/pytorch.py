import os
from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.integrations import Integration, _check_minimum_version
from sentry_sdk.scope import add_global_event_processor
from sentry_sdk.utils import package_version

if TYPE_CHECKING:
    from typing import Optional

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

            contexts = event.setdefault("contexts", {})
            contexts.setdefault("process", {})["pid"] = os.getpid()

            torch_context: "dict[str, object]" = {}

            run_id = os.environ.get("TORCHELASTIC_RUN_ID")
            if run_id and run_id != "none":
                torch_context["run_id"] = run_id

            rank = os.environ.get("RANK")
            if rank is not None:
                torch_context["rank"] = rank

            local_rank = os.environ.get("LOCAL_RANK")
            if local_rank is not None:
                torch_context["local_rank"] = local_rank

            world_size = os.environ.get("WORLD_SIZE")
            if world_size is not None:
                torch_context["world_size"] = world_size

            restart_count = os.environ.get("TORCHELASTIC_RESTART_COUNT")
            if restart_count is not None:
                torch_context["restart_count"] = restart_count

            if torch_context:
                contexts["torch"] = torch_context

            return event
