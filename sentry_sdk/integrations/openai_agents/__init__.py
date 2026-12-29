from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.utils import parse_version

from .patches import (
    _create_execute_final_output_wrapper,
    _create_execute_handoffs_wrapper,
    _create_get_model_wrapper,
    _create_run_single_turn_streamed_wrapper,
    _create_run_single_turn_wrapper,
    _create_run_streamed_wrapper,
    _create_run_wrapper,
    _patch_error_tracing,
)

try:
    # "agents" is too generic. If someone has an agents.py file in their project
    # or another package that's importable via "agents", no ImportError would
    # be thrown and the integration would enable itself even if openai-agents is
    # not installed. That's why we're adding the second, more specific import
    # after it, even if we don't use it.
    import agents
    from agents.version import __version__ as OPENAI_AGENTS_VERSION

except ImportError:
    raise DidNotEnable("OpenAI Agents not installed")


try:
    # AgentRunner methods moved in v0.8
    # https://github.com/openai/openai-agents-python/commit/3ce7c24d349b77bb750062b7e0e856d9ff48a5d5#diff-7470b3a5c5cbe2fcbb2703dc24f326f45a5819d853be2b1f395d122d278cd911
    from agents.run_internal import run_loop, turn_preparation, turn_resolution
except ImportError:
    run_loop = None  # type: ignore[assignment]
    turn_preparation = None  # type: ignore[assignment]
    turn_resolution = None  # type: ignore[assignment]


def _patch_runner() -> None:
    # Create the root span for one full agent run (including eventual handoffs)
    # Note agents.run.DEFAULT_AGENT_RUNNER.run_sync is a wrapper around
    # agents.run.DEFAULT_AGENT_RUNNER.run. It does not need to be wrapped separately.
    agents.run.DEFAULT_AGENT_RUNNER.run = _create_run_wrapper(  # type: ignore[method-assign]
        agents.run.DEFAULT_AGENT_RUNNER.run,
    )

    # Patch streaming runner
    agents.run.DEFAULT_AGENT_RUNNER.run_streamed = _create_run_streamed_wrapper(  # type: ignore[method-assign]
        agents.run.DEFAULT_AGENT_RUNNER.run_streamed,
    )


class OpenAIAgentsIntegration(Integration):
    """
    Typical interaction with the library:
    1. The user creates an Agent instance with configuration, including system instructions sent to every Responses API call.
    2. The user passes the agent instance to a Runner with `run()` and `run_streamed()` methods. The latter can be used to incrementally receive progress.
        - `Runner.run()` and `Runner.run_streamed()` are thin wrappers for `DEFAULT_AGENT_RUNNER.run()` and `DEFAULT_AGENT_RUNNER.run_streamed()`.
        - `DEFAULT_AGENT_RUNNER.run()` and `DEFAULT_AGENT_RUNNER.run_streamed()` are patched in `_patch_runner()` with `_create_run_wrapper()` and `_create_run_streamed_wrapper()`, respectively.
    3. In a loop, the agent repeatedly calls the Responses API, maintaining a conversation history that includes previous messages and tool results, which is passed to each call.
        - A Model instance is created at the start of the loop by calling the `run_internal.turn_preparation.get_model()`. We patch the Model instance using `patches._create_get_model_wrapper()`.
        - In each loop iteration, `run_single_turn()` or `run_single_turn_streamed()` is responsible for calling the Responses API, patched with `patches._create_run_single_turn_wrapper()` and `patches._create_run_single_turn_streamed_wrapper()`.
    4. On loop termination, `run_internal.turn_resolution.execute_final_output()` is called. The function is patched with `patches._create_execute_final_output_wrapper()`.

    Local tools are run based on the return value from the Responses API as a post-API call step in the above loop.
    Hosted MCP Tools are run as part of the Responses API call, and involve OpenAI reaching out to an external MCP server.
    An agent can handoff to another agent, also directed by the return value of the Responses API and run post-API call in the loop.
    Handoffs are a way to switch agent-wide configuration.
    - Handoffs are executed by calling `run_internal.turn_resolution.execute_handoffs()`. The method is patched with `patches._create_execute_handoffs_wrapper()`
    """

    identifier = "openai_agents"

    @staticmethod
    def setup_once() -> None:
        library_version = parse_version(OPENAI_AGENTS_VERSION)
        _check_minimum_version(OpenAIAgentsIntegration, library_version)

        _patch_error_tracing()
        _patch_runner()

        if run_loop is not None:
            agents.run.run_single_turn = _create_run_single_turn_wrapper(
                run_loop.run_single_turn
            )
            agents.run_internal.run_loop.run_single_turn_streamed = (
                _create_run_single_turn_streamed_wrapper(
                    run_loop.run_single_turn_streamed
                )
            )

        if turn_preparation is not None:
            agents.run_internal.run_loop.get_model = _create_get_model_wrapper(
                turn_preparation.get_model
            )

        if turn_resolution is not None:
            agents.run_internal.turn_resolution.execute_handoffs = (
                _create_execute_handoffs_wrapper(turn_resolution.execute_handoffs)
            )
            agents.run_internal.turn_resolution.execute_final_output = (
                _create_execute_final_output_wrapper(
                    turn_resolution.execute_final_output
                )
            )
