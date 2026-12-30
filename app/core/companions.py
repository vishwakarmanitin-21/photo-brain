"""Files that belong to a photo and go where it goes (FEAT-22).

The same shot as RAW, the few moving seconds of an iPhone Live Photo, and the small
files in which phones and editors note changes (.AAE, .XMP). They have the photo's name
and are in its folder. The photo stands for all of them: it alone is judged and shown.
"""
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable

from app.util.paths import SUPPORTED_EXTENSIONS, VIDEO_EXTENSIONS, extended_path

_NOTES = frozenset({".aae", ".xmp"})
_RAW = frozenset({
    ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".sr2", ".srf", ".raf",
    ".orf", ".rw2", ".pef", ".srw", ".3fr", ".iiq", ".erf", ".mrw", ".x3f",
})
_LIVE = frozenset({".mov", ".mp4"})
_LIVE_SECONDS = 4.0     # a Live Photo moves for about 3; a longer clip was filmed on purpose
# If a shot is there twice, they belong to the one the phone took.
_FIRST = {extension: place for place, extension in enumerate((".heic", ".heif", ".jpg", ".jpeg"))}
_CHECKED_AT_ONCE = 16


def _name(path: str) -> tuple[str, str]:
    """Folder and name without ending: what files that belong together share."""
    folder, name = os.path.split(os.path.normcase(os.path.normpath(path)))
    return folder, os.path.splitext(name)[0]


def _ending(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def _is_live(path: str) -> bool:
    from app.core.video import length_of     # OpenCV, only if there is such a file
    return 0.0 < length_of(path) <= _LIVE_SECONDS


def without_live_clips(files: list[str]) -> list[str]:
    """The files to look at: the moving part of a Live Photo is not one of its own."""
    photos = {_name(f) for f in files if _ending(f) in SUPPORTED_EXTENSIONS}
    beside = [f for f in files if _ending(f) in _LIVE and _name(f) in photos]
    if not beside:
        return files
    with ThreadPoolExecutor(max_workers=_CHECKED_AT_ONCE) as pool:
        live = {f for f, is_live in zip(beside, pool.map(_is_live, beside)) if is_live}
    return [f for f in files if f not in live]


class Companions:
    """Finds what belongs to a photo. `items`: every file that is an item of its own."""

    def __init__(self, items: Iterable[str]):
        self._items: set[str] = set()
        self._photos: dict[tuple[str, str], list[str]] = defaultdict(list)
        for path in items:
            self._items.add(os.path.normcase(os.path.normpath(path)))
            if _ending(path) not in VIDEO_EXTENSIONS:
                self._photos[_name(path)].append(os.path.normcase(os.path.normpath(path)))
        self._folders: dict[str, dict[str, list[str]]] = {}     # read once each

    def of(self, photo_path: str) -> list[str]:
        """The files that go where this photo goes, by name."""
        path = os.path.normpath(photo_path)
        if _ending(path) in VIDEO_EXTENSIONS:
            return []
        same_shot = self._photos.get(_name(path), [])
        first = min(same_shot, key=lambda p: (_FIRST.get(_ending(p), len(_FIRST)), p), default=None)
        beside = self._beside(path)
        found = [f for f in beside.get(os.path.normcase(os.path.basename(path)), ()) if _ending(f) in _NOTES]   # IMG_1.JPG.xmp
        if first is None or first == os.path.normcase(path):
            found += [f for f in beside.get(_name(path)[1], ())
                      if os.path.normcase(f) not in self._items
                      and (_ending(f) in _NOTES | _RAW or (_ending(f) in _LIVE and _is_live(f)))]
        return sorted(set(found))

    def _beside(self, path: str) -> dict[str, list[str]]:
        """The extra files of the photo's folder, by their name without ending."""
        folder = os.path.dirname(path)
        if folder not in self._folders:
            by_name: dict[str, list[str]] = defaultdict(list)
            try:
                names = os.listdir(extended_path(folder))
            except OSError:
                names = []
            for name in names:
                if _ending(name) in _NOTES | _RAW | _LIVE:
                    by_name[os.path.normcase(os.path.splitext(name)[0])].append(os.path.join(folder, name))
            self._folders[folder] = by_name
        return self._folders[folder]


def renamed_like(companion: str, photo_before: str, photo_after: str) -> str:
    """The companion's name when its photo is called `photo_after`: IMG_1.AAE beside
    IMG_1.HEIC becomes IMG_1_1.AAE if the photo had to be called IMG_1_1.HEIC."""
    name, before = os.path.basename(companion), os.path.basename(photo_before)
    if name.lower().startswith(before.lower()):     # IMG_1.JPG.xmp
        return photo_after + name[len(before):]
    return os.path.splitext(photo_after)[0] + os.path.splitext(name)[1]
