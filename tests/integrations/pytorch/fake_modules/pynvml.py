"""Stand-in for nvidia-ml-py. Devices come from FAKE_NVML_DEVICES (JSON list)."""

import json
import os


class NVMLError(Exception):
    pass


class _PciInfo:
    def __init__(self, bus_id, pci_device_id):
        self.busId = bus_id.encode()  # bytes, like older nvidia-ml-py
        self.pciDeviceId = pci_device_id


class _MemoryInfo:
    def __init__(self, total):
        self.total = total


def _devices():
    return json.loads(os.environ.get("FAKE_NVML_DEVICES", "[]"))


def nvmlInit():
    if os.environ.get("FAKE_NVML_FAIL") == "1":
        raise NVMLError("NVML Shared Library Not Found")


def nvmlShutdown():
    pass


def nvmlDeviceGetCount():
    return len(_devices())


def nvmlDeviceGetHandleByIndex(index):
    devices = _devices()
    if not 0 <= index < len(devices):
        raise NVMLError("Invalid Argument")
    return devices[index]


def nvmlDeviceGetHandleByUUID(uuid):
    for device in _devices():
        if device["uuid"] == uuid:
            return device
    raise NVMLError("Not Found")


def nvmlDeviceGetName(handle):
    return handle["name"].encode()


def nvmlDeviceGetUUID(handle):
    return handle["uuid"]


def nvmlDeviceGetPciInfo(handle):
    return _PciInfo(handle["pci_bus_id"], 0x220610DE)


def nvmlDeviceGetCudaComputeCapability(handle):
    return tuple(handle["compute_capability"])


def nvmlDeviceGetMemoryInfo(handle):
    return _MemoryInfo(10 * 1024**3)


def nvmlSystemGetDriverVersion():
    return os.environ.get("FAKE_NVML_DRIVER", "580.95.05")


def nvmlSystemGetCudaDriverVersion_v2():
    return int(os.environ.get("FAKE_NVML_CUDA_DRIVER", "13000"))
