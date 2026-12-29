"""Files that Windows shows in a folder while their contents are only online (OneDrive).

Opening one downloads it. Asking for its size or attributes does not.
"""
import os
from typing import Optional

_OFFLINE = 0x1000
_RECALL_ON_OPEN = 0x40000
_RECALL_ON_DATA_ACCESS = 0x400000
_ONLINE_ONLY = _OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS


def download_size(path: str) -> Optional[int]:
    """Bytes that opening this file would download; None if it is on this PC."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if getattr(info, "st_file_attributes", 0) & _ONLINE_ONLY:
        return info.st_size
    return None


def size_text(size: float) -> str:
    if size >= 1e9:
        return f"{size / 1e9:,.1f} GB"
    return f"{max(1, round(size / 1e6)):,} MB"
