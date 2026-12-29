"""How much memory this PC has."""
import ctypes
import sys

_UNKNOWN_GB = 8.0       # assume a small PC when it can't be read


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (name, ctypes.c_ulonglong) for name in (
            "total", "available", "total_page", "available_page",
            "total_virtual", "available_virtual", "available_extended")]


def total_memory_gb() -> float:
    if sys.platform != "win32":
        return _UNKNOWN_GB
    status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return _UNKNOWN_GB
    return status.total / 1024 ** 3
