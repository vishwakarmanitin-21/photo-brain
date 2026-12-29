"""Hash computation for duplicate detection."""
import hashlib
import logging
from typing import NamedTuple, Optional

import numpy as np
from PIL import Image, ImageFile
import imagehash

# Register HEIF/HEIC with Pillow before any decode (FEAT-02).
from app.core import image_formats  # noqa: F401

log = logging.getLogger("photobrain.hashing")

CHUNK_SIZE = 65536  # 64 KB


def compute_sha256(filepath: str) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except (IOError, OSError, PermissionError) as e:
        log.warning("Cannot hash %s: %s", filepath, e)
        return None


_ORIENTATION = 0x0112      # EXIF tag: how to turn the stored picture upright
_TURN_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _upright_phash(img: Image.Image, gray: Image.Image, hash_size: int) -> str:
    """The pHash of the picture as people see it, so a phone's sideways-stored original
    matches a copy that was saved upright (RANK-07).

    Shrunk first exactly as imagehash does, then turned: turning 32 x 32 pixels is free.
    """
    side = hash_size * 4
    small = gray.resize((side, side), Image.Resampling.LANCZOS)
    turn = _TURN_UPRIGHT.get(img.getexif().get(_ORIENTATION))
    if turn is not None:
        small = small.transpose(turn)
    return str(imagehash.phash(small, hash_size=hash_size))


def compute_phash(filepath: str, hash_size: int = 8) -> Optional[str]:
    try:
        # Context manager releases the OS file handle immediately; a handle
        # left open until GC can block the apply-move of this same file on
        # Windows (sharing violation).
        with Image.open(filepath) as img:
            return _upright_phash(img, img.convert("L"), hash_size)
    except Exception as e:
        log.warning("Cannot compute pHash for %s: %s", filepath, e)
        return None


class Decoded(NamedTuple):
    """What one decode of a photo gives; nothing but Nones if it can't be read."""
    phash: Optional[str] = None
    gray: Optional[np.ndarray] = None
    small: Optional[np.ndarray] = None      # in colour, at most _SMALL pixels long or a little more
    from_camera: bool = False               # it says which camera took it


_CAMERA_MAKE = 0x010F
_SMALL = 1024


def decode_once(filepath: str, hash_size: int = 8) -> Decoded:
    """Everything the scan needs from the pixels, verifying integrity.

    pHash and quality scoring both need the decoded image; computing them
    from a single decode halves the per-photo decode cost, the dominant
    time on large libraries. Truncated loading is disabled so a damaged
    file raises here and comes back empty — unhashable and
    unscoreable — instead of yielding partial pixels. PIL 'L' uses the
    same ITU-R 601 luma weights as OpenCV, so sharpness/brightness match.
    """
    previous = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with Image.open(filepath) as img:
            img.load()  # full decode; raises on truncation
            gray = img.convert("L")
            phash = _upright_phash(img, gray, hash_size)
            small = img.convert("RGB") if img.mode not in ("RGB", "L") else img
            small = small.reduce(max(1, max(small.size) // _SMALL)).convert("RGB")
            return Decoded(phash, np.asarray(gray), np.asarray(small), bool(img.getexif().get(_CAMERA_MAKE)))
    except Exception as e:
        log.warning("Cannot fingerprint/score %s: %s", filepath, e)
        return Decoded()
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous


def hamming_distance(hash1: str, hash2: str) -> int:
    h1 = int(hash1, 16)
    h2 = int(hash2, 16)
    return bin(h1 ^ h2).count("1")
