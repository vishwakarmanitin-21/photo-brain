"""Quality scoring for photos."""
import math
import logging
import statistics
from typing import Optional

import cv2

from app.core.image_io import read_image, verify_decodable, read_gray_verified
from app.core.models import Photo, Verdict, DupType
from app.core.sharpness import frame_sharpness

log = logging.getLogger("photobrain.scoring")

# Sharpness (see app/core/sharpness.py) at or above which a photo is decisively
# sharp: detail beyond this measures scene texture, not a better photo.
SHARPNESS_REF = 1000.0


def compute_sharpness(filepath: str) -> float:
    try:
        gray = read_image(filepath, cv2.IMREAD_GRAYSCALE)
        if gray is None:
            log.warning("Cannot read image for sharpness: %s", filepath)
            return 0.0
        return frame_sharpness(gray)
    except Exception as e:
        log.warning("Sharpness computation failed for %s: %s", filepath, e)
        return 0.0


def compute_brightness(filepath: str) -> float:
    try:
        gray = read_image(filepath, cv2.IMREAD_GRAYSCALE)
        if gray is None:
            log.warning("Cannot read image for brightness: %s", filepath)
            return 0.0
        return float(gray.mean())
    except Exception as e:
        log.warning("Brightness computation failed for %s: %s", filepath, e)
        return 0.0


def _normalized_sharpness(sharpness: float) -> float:
    if sharpness <= 0.0:
        return 0.0
    return min(1.0, math.log(sharpness + 1.0) / math.log(SHARPNESS_REF + 1.0))


def _exposure_quality(brightness: float) -> float:
    """Peak at mid-gray. A blown-out white frame scores like a black one."""
    return max(0.0, 1.0 - abs(brightness - 128.0) / 128.0)


# Exposure usability gate. A pitch-black or blown-out frame is effectively
# unviewable no matter how sharp it is, but the sharpness term (45% of the
# score) is deliberately contrast-normalized so darkness does NOT read as
# blur — which let a near-black-but-in-focus frame ride sharpness to a
# "decent" ~0.40 score. The gate multiplies the whole score toward zero at
# the exposure extremes so such frames land in the low-quality lane.
#
# It is exactly 1.0 across the entire normal range [_DARK_OK, _BRIGHT_OK]
# (real well-exposed photos measure ~80-180 mean gray), so it changes NOTHING
# for ordinary photos and leaves the pinned formula untouched there. Only the
# genuinely unusable extremes are pulled down.
_DARK_UNUSABLE = 20.0    # at/below this mean gray: effectively black
_DARK_OK = 64.0          # at/above this: darkness no longer gates the score
_BRIGHT_OK = 220.0       # at/below this: brightness no longer gates the score
_BRIGHT_UNUSABLE = 248.0  # at/above this mean gray: effectively blown out


def _exposure_usability(brightness: float) -> float:
    """Multiplier in [0, 1]: 1.0 across the usable band, ramping to 0 at the
    pitch-black / blown-out extremes. Purely a function of mean brightness."""
    if brightness <= _DARK_UNUSABLE or brightness >= _BRIGHT_UNUSABLE:
        return 0.0
    if brightness < _DARK_OK:
        return (brightness - _DARK_UNUSABLE) / (_DARK_OK - _DARK_UNUSABLE)
    if brightness > _BRIGHT_OK:
        return (_BRIGHT_UNUSABLE - brightness) / (_BRIGHT_UNUSABLE - _BRIGHT_OK)
    return 1.0


# With people in the photo, focus on their faces decides most of its sharpness: the
# frame that missed focus onto the background must lose to the one that hit the face.
_FACE_FOCUS_WEIGHT = 0.75

# The face and expression signals are 42% of the score. A photo with nobody in it
# is not a bad photo of people, so it earns this share of them, scaled by how good
# it is technically. 0.7 is what a typical people photo earns (median of 141 event
# photos), so scenery and people photos of equal quality rank side by side.
_FACE_SIGNALS = 0.42
_NO_FACE_SHARE = 0.7
_TECHNICAL = 1.0 - _FACE_SIGNALS
_NO_FACE_FACTOR = (_TECHNICAL + _FACE_SIGNALS * _NO_FACE_SHARE) / _TECHNICAL


def _technical_quality(sharpness: float, brightness: float, face_sharpness: float = 0.0) -> float:
    """Focus (45%) and exposure (13%). face_sharpness 0 means it wasn't measured."""
    focus = _normalized_sharpness(sharpness)
    if face_sharpness > 0.0:
        focus = (_FACE_FOCUS_WEIGHT * _normalized_sharpness(face_sharpness)
                 + (1.0 - _FACE_FOCUS_WEIGHT) * focus)
    return 0.45 * focus + 0.13 * _exposure_quality(brightness)


def compute_quality_score(
    sharpness: float,
    brightness: float,
    face_count: int = 0,
    eyes_open_score: float = 0.0,
    smile_score: float = 0.0,
    subject_isolation: float = 0.0,
    expression_naturalness: float = 0.0,
    head_pose_frontal: float = 0.0,
    face_sharpness: float = 0.0,
) -> float:
    """Weighted quality score in [0, 1].

    Every term is normalized to [0, 1] before weighting, so the weights mean what
    they say: 45% focus, 13% exposure and 42% across the face signals. Without a
    face those 42% don't apply and the photo is judged on focus and exposure.

    The sum is then multiplied by an exposure usability gate
    (`_exposure_usability`), which is 1.0 across the normal range but collapses the
    score of a pitch-black or blown-out frame however sharp it is.
    """
    technical = _technical_quality(sharpness, brightness, face_sharpness)
    if face_count > 0:
        base = technical + _face_points(
            face_count, eyes_open_score, smile_score, subject_isolation,
            expression_naturalness, head_pose_frontal)
    else:
        base = technical * _NO_FACE_FACTOR
    return base * _exposure_usability(brightness)


def _face_points(face_count: int, eyes_open: float, smile: float, isolation: float,
                 naturalness: float, frontal: float) -> float:
    return (
        0.10 * (min(face_count, 3) / 3.0)
        + 0.12 * eyes_open
        + 0.09 * smile
        + 0.05 * isolation
        + 0.04 * naturalness
        + 0.02 * frontal
    )


# What losing the face costs a frame whose near-identical siblings show one: more
# than the KEEP_GAP, so it is not kept beside them, but less than a blink.
_LOST_FACE_PENALTY = 0.08


def score_lost_faces(group: list["Photo"]) -> None:
    """Re-score the frames of a near-identical group in which the face is gone.

    When most of the group shows a face, a frame without one is that same photo
    with the person turned away or missed, not a landscape, so it must be compared
    as a people photo.
    """
    with_face = [p for p in group if p.face_count > 0]
    lost = [p for p in group if p.face_count == 0 and p.quality_score > 0.0]
    if not lost or len(with_face) * 2 < len(group):
        return
    typical = statistics.median(
        _face_points(p.face_count, p.eyes_open_score, p.smile_score, p.subject_isolation,
                     p.expression_naturalness, p.head_pose_frontal) for p in with_face)
    # Whether the person is in focus can't be told without their face, so a crisp
    # background earns the frame nothing beyond what its siblings have.
    sibling_technical = statistics.median(
        _technical_quality(p.sharpness, p.brightness, p.face_sharpness) for p in with_face)
    for p in lost:
        technical = min(_technical_quality(p.sharpness, p.brightness), sibling_technical)
        base = technical + typical - _LOST_FACE_PENALTY
        p.quality_score = max(0.0, base) * _exposure_usability(p.brightness)


def score_photo(filepath: str) -> tuple[float, float, float]:
    """Return (sharpness, brightness, quality_score) from a single decode.

    Reads the photo exactly once (grayscale, integrity-checked together):
    a truncated/corrupt file comes back as None and stays unscoreable
    (0, 0, 0) so it surfaces for review instead of being silently kept.

    Note: quality_score here uses face_count=0. The score is recalculated
    after face detection in the scan pipeline with the actual face count.
    """
    sharpness = 0.0
    brightness = 0.0
    try:
        gray = read_gray_verified(filepath)
        if gray is None:
            log.warning("Skipping score for unreadable image: %s", filepath)
        else:
            sharpness = frame_sharpness(gray)
            brightness = float(gray.mean())
    except Exception as e:
        log.warning("Scoring failed for %s: %s", filepath, e)
    quality = compute_quality_score(sharpness, brightness)
    return sharpness, brightness, quality


def rescore_with_faces(photo: "Photo") -> float:
    """Recalculate quality score incorporating face count, expressions, and isolation."""
    return compute_quality_score(
        photo.sharpness, photo.brightness, photo.face_count,
        photo.eyes_open_score, photo.smile_score, photo.subject_isolation,
        photo.expression_naturalness, photo.head_pose_frontal,
        photo.face_sharpness,
    )


# Max quality gap (on the [0,1] score) within which a lower-ranked photo is
# still worth keeping alongside the best. Beyond this the runner-up is clearly
# worse, so keeping it just clutters the KEEP set with an inferior near-dup.
KEEP_GAP = 0.05

# A photo scoring below this on the [0,1] scale is genuinely low quality —
# clearly blurry, or too dark/bright to use. Such a photo is FLAGGED for the
# user (verdict REVIEW) rather than auto-kept: REVIEW is skipped on apply, so
# nothing is moved or deleted until the user decides. Deliberately
# conservative: a decent no-face snapshot lands around 0.40+, so only real
# junk falls below. The exposure usability gate feeds this — a near-black
# frame that used to ride sharpness to ~0.40 now lands well under the bar.
LOW_QUALITY_THRESHOLD = 0.25


# A video is softer than a photo and may show a sunset or a night: of 27 good ones the
# softest measured 6 and the darkest 46. Only what plainly shows nothing is called poor.
_VIDEO_SOFT, _VIDEO_DARK, _VIDEO_BRIGHT = 3.0, 25.0, 240.0


def best_first(photo: Photo) -> tuple:
    """Sort key within a group. Copies of a video differ only in how much is left of it."""
    return (-photo.file_size if photo.is_video else -photo.quality_score, photo.filepath)


def is_low_quality(photo: Photo) -> bool:
    """True if a scoreable photo sits below the low-quality bar — clearly
    blurry, or too dark/bright to be usable. Applies whether the photo stands
    alone or sits inside a duplicate/similar group. Unscoreable (unreadable)
    photos are not "low quality"; they are handled separately as REVIEW."""
    scoreable = photo.sharpness > 0.0 or photo.brightness > 0.0
    if photo.is_video:
        return scoreable and (photo.sharpness < _VIDEO_SOFT or not _VIDEO_DARK <= photo.brightness <= _VIDEO_BRIGHT)
    # Without a face the score is stretched to stay comparable with people photos;
    # the bar moves with it, so the same photos count as junk.
    bar = LOW_QUALITY_THRESHOLD * (_NO_FACE_FACTOR if photo.face_count == 0 else 1.0)
    return scoreable and photo.quality_score < bar


def is_blank(photo: Photo) -> bool:
    """True if there is nothing in the photo that could be in focus (sharpness.shows_nothing)."""
    return not photo.is_video and photo.sharpness <= 0.0 < photo.brightness


def is_low_quality_singleton(photo: Photo) -> bool:
    """Back-compat name for a standalone low-quality photo."""
    return is_low_quality(photo)


def effective_keep_count(photos: list[Photo], max_keep: int) -> int:
    """How many top photos to keep, given the quality gaps between them.

    Always keeps the best photo, then keeps each next-ranked photo (up to
    max_keep) only while it stays within KEEP_GAP of the best. Near-equal
    alternates are all kept; a clearly-worse runner-up trims the set back
    toward 1. max_keep is the ceiling — the user's setting still caps it.
    """
    if not photos:
        return 0
    if max_keep <= 1:
        return max(0, max_keep)
    ranked = sorted(photos, key=lambda p: (-p.quality_score, p.filepath))
    best = ranked[0].quality_score
    keep = 1
    for p in ranked[1:max_keep]:
        if best - p.quality_score <= KEEP_GAP:
            keep += 1
        else:
            break
    return keep


def suggest_verdicts(
    photos: list[Photo], keep_count: int = 2
) -> list[Photo]:
    """Sort by quality descending, mark top N as KEEP, rest as ARCHIVE.

    Respects user_override: photos manually set by the user are not changed.
    Single-photo clusters (standalone photos, no duplicates) get KEEP,
    except:
      - unreadable/unscoreable files stay undecided (REVIEW) so the user
        actually looks at them instead of silently keeping a broken file;
      - clearly low-quality photos (blurry, or too dark/bright to use) are
        FLAGGED for review (REVIEW), not auto-kept and not auto-moved — the
        user does the final sweep. REVIEW is skipped on apply, so nothing
        moves until they decide.

    Multi-photo groups keep the best N and archive the redundant rest — but
    when even the best frame is below the low-quality bar the whole group is
    junk, so every member is flagged REVIEW instead of keeping "the best of a
    bad bunch". (A clearly-worse near-duplicate of a GOOD keeper is still
    ARCHIVE, as before — that is redundancy, not junk.)
    """
    if len(photos) <= 1:
        for p in photos:
            if p.user_override:
                continue
            if p.sharpness <= 0.0 and p.brightness <= 0.0:
                p.verdict = Verdict.REVIEW
            elif is_low_quality(p):
                p.verdict = Verdict.REVIEW
            else:
                p.verdict = Verdict.KEEP
        return photos

    # Best first, then filepath asc for deterministic tiebreak
    ranked = sorted(photos, key=best_first)

    # Is there a genuinely usable frame here at all? The top-ranked photo is
    # the group's best; if even that is a scoreable-but-low-quality frame, the
    # whole group is junk and every member is flagged rather than partly kept.
    best = ranked[0]
    whole_group_is_junk = is_low_quality(best)

    kept = 0
    for p in ranked:
        if p.user_override:
            continue
        if whole_group_is_junk:
            p.verdict = Verdict.REVIEW
        elif kept < keep_count:
            p.verdict = Verdict.KEEP
            kept += 1
        else:
            p.verdict = Verdict.ARCHIVE
    return ranked
