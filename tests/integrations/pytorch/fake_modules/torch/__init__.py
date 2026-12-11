"""Stand-in for torch: only what the PyTorch integration and its tests touch."""

import os


class AcceleratorError(RuntimeError):
    """torch.AcceleratorError (PyTorch 2.8+); torch sets error_code from C++."""

    def __init__(self, message, error_code=None):
        super().__init__(message)
        if error_code is not None:
            self.error_code = error_code


class version:
    cuda = os.environ.get("FAKE_TORCH_CUDA", "13.0")


class cuda:
    @staticmethod
    def is_initialized():
        return os.environ.get("FAKE_TORCH_CUDA_INITIALIZED") == "1"
