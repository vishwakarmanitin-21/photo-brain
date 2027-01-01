"""Copying photos to another folder, in groups, with the originals untouched (FEAT-14).

For a folder that others share, or to hand photos on. Up to three groups: the kept
photos, the other ones worth having, and those PhotoBrain is not sure about.
"""
import filecmp
import logging
import os
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Iterable, Mapping, Optional

from app.core.auto_shortlist import EXACT_COPY, NEAR_FAMILY, NOT_FAMILY, PERHAPS_FAMILY, Suggestion
from app.core.companions import Companions, renamed_like
from app.core.models import Photo, Verdict
from app.util.paths import copy_no_overwrite, extended_path

log = logging.getLogger("photobrain.copy_out")


class Group(Enum):
    """The value is the name of its folder."""
    BEST = "Best"
    REST = "Not so great"
    CHECK = "Check these"


@dataclass(frozen=True)
class CopyResult:
    copied: int = 0
    there_already: int = 0      # from an earlier copy
    failed: int = 0


def group_photos(photos: Iterable[Photo], suggestions: Mapping[str, Suggestion], wanted: Iterable[Group],
                 only_family: bool = False) -> dict[Group, list[Photo]]:
    """The photos of each wanted group, every photo in one of them at most.

    Left out: exact copies, screenshots and documents that are set aside, files that
    can't be read, and with `only_family` every photo without the family.
    """
    wanted = set(wanted)
    found: dict[Group, list[Photo]] = {group: [] for group in Group if group in wanted}
    for photo in photos:
        group = _group_of(photo, suggestions.get(photo.id), wanted, only_family)
        if group is not None:
            found[group].append(photo)
    return found


def _group_of(photo: Photo, suggestion: Optional[Suggestion], wanted: set[Group],
              only_family: bool) -> Optional[Group]:
    if photo.verdict not in (Verdict.KEEP, Verdict.ARCHIVE):
        return None
    kept = photo.verdict == Verdict.KEEP
    if not kept and suggestion is not None:
        if suggestion.clutter or suggestion.reason == EXACT_COPY or (only_family and suggestion.reason == NOT_FAMILY):
            return None
    if Group.CHECK in wanted and suggestion is not None and suggestion.check and not photo.user_override:
        return Group.CHECK
    if kept:
        return Group.BEST if Group.BEST in wanted else None
    if suggestion is not None and suggestion.reason in (PERHAPS_FAMILY, NEAR_FAMILY):
        return None
    return Group.REST if Group.REST in wanted else None


def copy_groups(groups: Mapping[Group, list[Photo]], places: Mapping[str, str], target: str,
                all_photos: Iterable[Photo], progress: Optional[Callable[[int, int], None]] = None) -> CopyResult:
    """Copy the photos to `target`, each group in a folder of its own if there are several.

    `places` is the subfolder of each photo (app.core.arrange). Nothing is overwritten,
    and a photo that is there from an earlier copy is not copied again.
    """
    filled = [group for group, photos in groups.items() if photos]
    plan = [(photo, os.path.join(target, group.value if len(filled) > 1 else "", places.get(photo.id, "")))
            for group in filled for photo in groups[group]]
    return copy_photos(plan, all_photos, progress)


def copy_photos(plan: list[tuple[Photo, str]], all_photos: Iterable[Photo],
                progress: Optional[Callable[[int, int], None]] = None) -> CopyResult:
    """Copy each photo, and what belongs to it, into the folder named beside it."""
    companions = Companions(p.filepath for p in all_photos)
    copied = there = failed = 0
    for number, (photo, folder) in enumerate(plan):
        if progress:
            progress(number, len(plan))
        try:
            os.makedirs(extended_path(folder), exist_ok=True)
            source = os.path.normpath(photo.filepath)
            placed, was_there = _copy_once(source, os.path.join(folder, os.path.basename(source)))
            for extra in companions.of(source):
                _copy_once(extra, renamed_like(extra, source, placed))
            there += was_there
            copied += not was_there
        except OSError as error:
            log.error("Failed to copy %s: %s", photo.filepath, error)
            failed += 1
    return CopyResult(copied, there, failed)


def _copy_once(source: str, wanted: str) -> tuple[str, bool]:
    """(where the copy is, whether it was there already)."""
    stem, ending = os.path.splitext(wanted)
    number, candidate = 0, wanted
    while os.path.exists(extended_path(candidate)):
        if _same(source, candidate):
            return candidate, True
        number += 1
        candidate = f"{stem}_{number}{ending}"
    return copy_no_overwrite(source, wanted), False


def _same(one: str, other: str) -> bool:
    one, other = extended_path(one), extended_path(other)
    return os.path.getsize(one) == os.path.getsize(other) and filecmp.cmp(one, other, shallow=False)
