import os

# torch sets this module attribute while a profiler is active.
_is_profiler_enabled = os.environ.get("FAKE_TORCH_PROFILER") == "1"
