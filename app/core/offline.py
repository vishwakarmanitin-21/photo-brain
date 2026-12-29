"""Keep the face library off the internet (SAFE-13).

MediaPipe reports its use to play.googleapis.com each time a detector closes: 116
bytes with version numbers, no picture (captured 2026-12-29, version 0.10.35). It has
no switch for that, and PhotoBrain promises that nothing leaves the PC. The library
reaches the internet only through Windows' wininet.dll, so its own link to the
function that sends is pointed at one that says "failed", in this program's memory only.
Windows contacts nobody before that call. The calls that prepare it must succeed: the
library ends the whole program if they don't.
"""
import ctypes
import logging
import sys
import threading
from ctypes import wintypes

log = logging.getLogger("photobrain.offline")

_PAGE_READWRITE = 0x04
_PAGE_EXECUTE_READ = 0x20
_COMMIT_AND_RESERVE = 0x3000
_SEND = "HttpSendRequestA"
_ALWAYS_FAIL = b"\x31\xc0\xc3"      # x64: return 0

_lock = threading.Lock()
_fail_address = 0
_mediapipe = None


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k.VirtualAlloc.restype = ctypes.c_void_p
    k.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    return k


def _protect(k, address: int, size: int, how: int) -> int:
    before = wintypes.DWORD()
    if not k.VirtualProtect(address, size, how, ctypes.byref(before)):
        raise ctypes.WinError(ctypes.get_last_error())
    return before.value


def internet_links(library: ctypes.CDLL) -> dict[str, int]:
    """Where the loaded library keeps the addresses of the internet functions it calls."""
    base = library._handle

    def number(offset: int) -> int:
        return ctypes.c_uint32.from_address(base + offset).value

    entry = number(number(0x3C) + 24 + 112 + 8)     # the import table of a 64-bit DLL
    links = {}
    while number(entry + 12):
        if ctypes.string_at(base + number(entry + 12)).lower() == b"wininet.dll":
            names, addresses = number(entry), number(entry + 16)
            i = 0
            while name := ctypes.c_uint64.from_address(base + names + 8 * i).value:
                links[ctypes.string_at(base + name + 2).decode()] = base + addresses + 8 * i
                i += 1
        entry += 20
    return links


def is_cut_off(library: ctypes.CDLL) -> bool:
    """Whether the only call with which the library can send anything now says "failed"."""
    link = internet_links(library).get(_SEND)
    return link is not None and ctypes.c_uint64.from_address(link).value == _fail_address


def cut_off(library: ctypes.CDLL) -> None:
    """Make sending fail for this one library. Others are not affected."""
    global _fail_address
    k = _kernel32()
    if not _fail_address:
        address = k.VirtualAlloc(None, len(_ALWAYS_FAIL), _COMMIT_AND_RESERVE, _PAGE_READWRITE)
        if not address:
            raise ctypes.WinError(ctypes.get_last_error())
        ctypes.memmove(address, _ALWAYS_FAIL, len(_ALWAYS_FAIL))
        _protect(k, address, len(_ALWAYS_FAIL), _PAGE_EXECUTE_READ)
        _fail_address = address
    link = internet_links(library).get(_SEND)
    if link is not None:
        before = _protect(k, link, 8, _PAGE_READWRITE)
        ctypes.c_uint64.from_address(link).value = _fail_address
        _protect(k, link, 8, before)


def load_mediapipe():
    """The mediapipe module, unable to reach the internet. Import it only through here."""
    global _mediapipe
    with _lock:
        if _mediapipe is None:
            import mediapipe
            if sys.platform == "win32":
                from mediapipe.tasks.python.core import mediapipe_c_bindings
                library = mediapipe_c_bindings.load_raw_library()
                cut_off(library)
                if not is_cut_off(library):
                    log.warning("The face library may still send usage data: its sending call was not found")
            _mediapipe = mediapipe
    return _mediapipe
