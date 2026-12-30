"""Shots of one moment together, so that the user judges a choice by seeing it (UX-32).

Pure logic: no Qt, no files. app.core.auto_shortlist decides; this says which photos
belong side by side on the screen, and in a few words how they differ.
"""
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional, Sequence

from app.core.auto_shortlist import EXACT_COPY, Suggestion, is_shown
from app.core.family import FamilyMatch
from app.core.models import Face, Photo, Verdict

# Reasons that say a better shot was kept, but not why it is better.
_GENERAL = {"Better shot kept", "Almost as good"}

# How big a difference must be before it is given as the reason: when in doubt the user
# is told that the shots are much the same.
_EYES_LESS_OPEN = 0.20
_EYES_WIDE_ENOUGH = 0.60
_SMILES_LESS = 0.30
_SOFTER = 0.60          # of the kept shot's sharpness
_FURTHER_FROM_GOOD_LIGHT = 25.0


@dataclass(frozen=True)
class Moment:
    """Two or more shots to choose from: first the suggested one, then its closest rivals."""
    shots: tuple[Photo, ...]
    unsure: bool        # the app is not sure of its choice here
    copies: tuple[Photo, ...] = ()      # of these shots: not shown, there is nothing to choose

    @property
    def id(self) -> str:
        return self.shots[0].id


def group_moments(photos: Sequence[Photo], suggestions: Mapping[str, Suggestion]) -> list[Moment]:
    """The moments with a choice to make, in the order of `photos`.

    Copies are left out: they look the same, so there is nothing to choose. So are the
    shots of a moment of which nothing was worth keeping.
    """
    here = {p.id: p for p in photos}
    rivals: dict[str, list[Photo]] = {}
    for photo in photos:
        suggestion = suggestions[photo.id]
        best = suggestion.better_photo_id
        if best in here and suggestion.reason != EXACT_COPY and not photo.is_video:
            rivals.setdefault(best, []).append(photo)

    def closest_first(photo: Photo) -> tuple:
        suggestion = suggestions[photo.id]
        return not suggestion.check, suggestion.reason not in _GENERAL, -photo.quality_score, photo.filepath

    moments = []
    for best_id in (p.id for p in photos if p.id in rivals):
        best = suggestions[best_id]
        if best.verdict != Verdict.KEEP and not best.check:
            continue
        shots, copies = [here[best_id]], []
        seen = {here[best_id].sha256}
        for photo in sorted(rivals[best_id], key=closest_first):
            if not photo.sha256 or photo.sha256 not in seen:
                shots.append(photo)
                seen.add(photo.sha256)
            else:
                copies.append(photo)
        if len(shots) > 1:
            moments.append(Moment(tuple(shots), any(suggestions[p.id].check for p in shots), tuple(copies)))
    return moments


def describe(photo: Photo, suggestion: Suggestion, kept: Optional[Photo],
             family: Optional[Mapping[str, FamilyMatch]] = None) -> str:
    """The reason for a suggestion; for a weaker shot, what is weaker about it."""
    if kept is None or suggestion.reason not in _GENERAL:
        return suggestion.reason
    return _difference(photo, _faces(photo, family), kept, _faces(kept, family))


def _faces(photo: Photo, family: Optional[Mapping[str, FamilyMatch]]) -> list[Face]:
    match = family.get(photo.id) if family is not None else None
    return list(match.faces) if match else [face for face in photo.faces if face.main]


def _difference(photo: Photo, faces: list[Face], kept: Photo, kept_faces: list[Face]) -> str:
    seen, kept_seen = [f for f in faces if is_shown(f)], [f for f in kept_faces if is_shown(f)]
    if len(seen) < len(kept_seen):
        return "Fewer faces to be seen" if len(faces) < len(kept_faces) else "Somebody looks away"
    if seen and kept_seen:
        eyes, kept_eyes = _least(f.eyes_open for f in seen), _least(f.eyes_open for f in kept_seen)
        if eyes is not None and kept_eyes is not None and (
                eyes < _EYES_WIDE_ENOUGH and kept_eyes - eyes >= _EYES_LESS_OPEN):
            return "Eyes less open"
        if _much_softer(_least(f.sharpness for f in seen), _least(f.sharpness for f in kept_seen)):
            return "Faces less sharp"
        if _average(f.smile for f in kept_seen) - _average(f.smile for f in seen) >= _SMILES_LESS:
            return "Smiling less"
    elif _much_softer(photo.sharpness, kept.sharpness):
        return "Less sharp"
    if abs(photo.brightness - 128) - abs(kept.brightness - 128) >= _FURTHER_FROM_GOOD_LIGHT:
        return "Darker" if photo.brightness < 128 else "Brighter"
    return "Much the same"


def _least(values: Iterable[Optional[float]]) -> Optional[float]:
    return min((v for v in values if v is not None), default=None)


def _average(values: Iterable[Optional[float]]) -> float:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else 0.0


def _much_softer(sharpness: Optional[float], kept: Optional[float]) -> bool:
    return bool(sharpness and kept) and sharpness < kept * _SOFTER
