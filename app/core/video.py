"""Looking into a video (FEAT-13): a few frames spread over it stand for the whole.

A video goes through the same steps as a photo. Its focus and light are the typical
ones of its frames, and its best frame is the picture shown for it. The file is only
ever read.
"""
import logging
import os
import re
import statistics
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator, Optional

import cv2
import imagehash
import numpy as np
from PIL import Image

from app.core.sharpness import frame_sharpness

log = logging.getLogger("photobrain.video")

FRAMES = 8                  # looked at per video, evenly spread
_PEOPLE_EVERY = 4.0         # seconds; in a long video somebody is often only seen for a few
_PEOPLE_FRAMES = 24         # at most; each takes about as long as a photo
_HASHED = (4, 1, 6)         # the frames that must match in a copy; the first is the main one
ACCIDENT_SECONDS = 2.0      # shorter than this was most likely started by accident


@dataclass(frozen=True)
class VideoLook:
    seconds: float
    sharpness: float
    brightness: float
    still_at: float             # seconds into the video of its clearest frame
    hashes: tuple[str, ...]     # fingerprints of the _HASHED frames


def _open(filepath: str) -> cv2.VideoCapture:
    return cv2.VideoCapture(filepath, cv2.CAP_FFMPEG)


def _length(capture: cv2.VideoCapture) -> float:
    fps, count = capture.get(cv2.CAP_PROP_FPS), capture.get(cv2.CAP_PROP_FRAME_COUNT)
    return count / fps if fps > 0 and count > 0 else 0.0


def length_of(filepath: str) -> float:
    """How long a video is, in seconds; 0 if it can't be read."""
    capture = _open(filepath)
    try:
        return _length(capture)
    finally:
        capture.release()


def _frame_at(capture: cv2.VideoCapture, seconds: float) -> Optional[np.ndarray]:
    for back in (0.0, 0.0, 0.5):    # in camcorder files the first jump fails, the next one works
        capture.set(cv2.CAP_PROP_POS_MSEC, 1000.0 * max(0.0, seconds - back))
        ok, frame = capture.read()
        if ok and frame is not None and frame.size:
            return frame
    return None


def frames(filepath: str, count: int = FRAMES) -> Iterator[tuple[int, float, np.ndarray]]:
    """(number, seconds into the video, upright BGR picture) of evenly spread frames.
    Those that can't be read are left out."""
    capture = _open(filepath)
    try:
        length = _length(capture)
        for number in range(count):
            at = round(length * (number + 0.5) / count, 3)
            frame = _frame_at(capture, at)
            if frame is not None:
                yield number, at, frame
    finally:
        capture.release()


def frames_for_people(seconds: float) -> int:
    """How many frames of a video to search for people. Of 109 phone videos with the
    family, 8 frames surely found them in 62 and 24 frames in 72, nearly all long ones."""
    return max(FRAMES, min(_PEOPLE_FRAMES, round(seconds / _PEOPLE_EVERY)))


def read_frame(filepath: str, seconds: float) -> Optional[np.ndarray]:
    """One upright BGR picture out of a video, or None."""
    capture = _open(filepath)
    try:
        return _frame_at(capture, seconds)
    finally:
        capture.release()


def look_into(filepath: str) -> Optional[VideoLook]:
    """What a video's frames say about it, or None if it can't be read."""
    capture = _open(filepath)
    seconds = _length(capture)
    capture.release()
    seen, hashes = [], {}
    for number, at, frame in frames(filepath):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        seen.append((frame_sharpness(gray), float(gray.mean()), at))
        if number in _HASHED:
            hashes[number] = str(imagehash.phash(Image.fromarray(gray)))
    if not seen:
        log.warning("Cannot read any picture of %s", filepath)
        return None
    # The clearest frame that is neither black nor white: videos often fade in.
    lit = [s for s in seen if 40.0 < s[1] < 220.0] or seen
    return VideoLook(
        seconds, statistics.median(s[0] for s in seen), statistics.median(s[1] for s in seen),
        max(lit)[2], tuple(hashes[n] for n in _HASHED) if len(hashes) == len(_HASHED) else ())


# ── when it was taken ──
# Cameras name files by local time: VID_20240611_153000, 20240611_153000. Google's use UTC.
_NAMED = re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)[_\-](\d\d)(\d\d)(\d\d)(?!\d{4,})")
_CAMCORDER = (".mts", ".m2ts", ".avi")  # they hold no date that can be read simply
_MAC_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def taken_at(filepath: str) -> Optional[str]:
    """When a video was taken, ISO 8601 in local time, or None if nothing tells."""
    name = os.path.basename(filepath)
    match = None if name.upper().startswith("PXL") else _NAMED.search(name)
    if match:
        try:
            return datetime(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    try:
        if filepath.lower().endswith(_CAMCORDER):
            return datetime.fromtimestamp(os.path.getmtime(filepath)).replace(microsecond=0).isoformat()
        made = _creation_time(filepath)
    except (OSError, struct.error, ValueError, OverflowError) as error:
        log.debug("No date in %s: %s", filepath, error)
        return None
    return made.astimezone().replace(tzinfo=None).isoformat() if made else None


def _creation_time(filepath: str) -> Optional[datetime]:
    """The creation time in an MP4 or MOV file's header (moov/mvhd), or None."""
    with open(filepath, "rb") as f:
        end = os.fstat(f.fileno()).st_size
        inside = _find_box(f, 0, end, b"moov")
        header = _find_box(f, *inside, b"mvhd") if inside else None
        if not header:
            return None
        f.seek(header[0])
        version = f.read(4)[0]
        since_1904 = struct.unpack(">Q", f.read(8))[0] if version == 1 else struct.unpack(">I", f.read(4))[0]
    made = _MAC_EPOCH + timedelta(seconds=since_1904)
    return made if made.year >= 1990 else None      # 0 or a clock that was never set


def _find_box(f, start: int, end: int, wanted: bytes) -> Optional[tuple[int, int]]:
    """Where the contents of an MP4 box begin and end. Boxes are skipped, not read."""
    while start + 8 <= end:
        f.seek(start)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - start
        if size < head:
            return None
        if kind == wanted:
            return start + head, start + size
        start += size
    return None


def length_text(seconds: float) -> str:
    """0:07, 12:30 or 1:02:03."""
    whole = max(0, round(seconds))
    hours, minutes, rest = whole // 3600, whole // 60 % 60, whole % 60
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"
