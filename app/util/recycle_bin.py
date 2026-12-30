"""How much a drive's Recycle Bin holds, so that "you can bring it back" is true.

Windows deletes for good, without asking, what doesn't fit, and anything on a network
drive or a memory stick. Only looked up, never changed.
"""
import ctypes
import os
import shutil
from typing import Optional

_FIXED_DRIVE = 3
_BINS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_USUAL_SHARE = 0.05     # of the drive, if Windows was never asked to change it


def recycle_bin_room(path: str) -> Optional[int]:
    """Bytes the Recycle Bin of this path's drive can hold; 0 if there is none or it is
    switched off; None if it can't be found out."""
    if os.name != "nt":
        return None
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if drive.startswith("\\\\"):
        return 0
    root = drive + "\\"
    if ctypes.windll.kernel32.GetDriveTypeW(root) != _FIXED_DRIVE:
        return 0
    try:
        room = _set_by_user(root)
        return room if room is not None else int(shutil.disk_usage(root).total * _USUAL_SHARE)
    except OSError:
        return None


def _set_by_user(root: str) -> Optional[int]:
    """What the drive's bin is set to in the registry, or None if nothing is."""
    import winreg
    volume = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, volume, 64):
        return None
    guid = volume.value[volume.value.find("{"):volume.value.find("}") + 1]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{_BINS}\\{guid}") as key:
            values = {}
            for name in ("NukeOnDelete", "MaxCapacity"):
                try:
                    values[name] = winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        return None
    if values.get("NukeOnDelete"):
        return 0
    return int(values["MaxCapacity"]) * 1024 * 1024 if "MaxCapacity" in values else None
