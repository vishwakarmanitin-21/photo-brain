"""Decide for every photo whether to keep it, so the user only has a final check.

Pure selection logic: no Qt, no file access. It suggests KEEP or ARCHIVE (set aside,
reversible) with a short reason, and never DELETE. Nothing moves until the user
applies the result, and a photo the user decided on is never changed.

It leans on what the app judges well: repeats of one moment, missed focus, shut
eyes, unusable exposure. The overall score only chooses between shots of the same
moment, except at the strictest level.
"""
import re
from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Iterable, Mapping, NamedTuple, Optional, Sequence

from app.core.clutter import is_screenshot, name_clutter
from app.core.family import FamilyMatch, judge_family_photo, judge_people
from app.core.hashing import hamming_distance
from app.core.models import Face, Photo, Verdict
from app.core.scoring import best_first, is_blank, is_low_quality
from app.core.video import ACCIDENT_SECONDS


class Amount(Enum):
    """How much to keep. Values are stored in the user's settings."""
    MORE = "more"
    BALANCED = "balanced"
    BEST = "best"


@dataclass(frozen=True)
class _Rules:
    window_seconds: float       # shots this close in time can be one moment ...
    alike: int                  # ... if their fingerprints differ by at most this (64 = any),
    alike_later: int            # or by at most this when more than _BURST_SECONDS apart
    drop_faulty: bool           # set aside a shot with a fault even if it is the only one
    drop_below: float           # set aside this share of each event, weakest first


# Fingerprints of unrelated wedding photos differ by 32 on average and by 26 or less
# in one pair in ten; shots within 5 seconds of each other by 18. With one limit of 22,
# 4 of 55 photos set aside for a "better shot" showed another scene, 3 of them differing
# by 20 or more and over 10 seconds apart. Keeping a repeat costs less than losing a scene.
_BURST_SECONDS = 10
_RULES = {
    Amount.MORE: _Rules(window_seconds=10, alike=16, alike_later=16, drop_faulty=False, drop_below=0.0),
    Amount.BALANCED: _Rules(window_seconds=60, alike=22, alike_later=16, drop_faulty=True, drop_below=0.0),
    Amount.BEST: _Rules(window_seconds=120, alike=64, alike_later=64, drop_faulty=True, drop_below=0.5),
}
# On an outing people take turns in front of the same view. Where any two shots within the
# window are one moment, those of other family members still have to look alike for it.
# Of 180 photos picked by eye from a phone folder, "only the best" then keeps 83 instead
# of 62, and 25 instead of 19 of 40 from a wedding; it keeps a fifth of the family's photos.
_OTHERS_ALIKE = _RULES[Amount.BALANCED]

# WhatsApp removes the time from a picture, but its name gives the day and the order of
# sending. Set by eye on 446 of them: all 14 pairs within these limits were repeats,
# while 3 of the 5 further apart in number, and most that look less alike, were not.
_SENT_NAME = re.compile(r"^IMG-(\d{8})-WA(\d+)", re.IGNORECASE)
_SENT_NEAR = 10         # numbers apart
_SENT_ALIKE = 16

# On 141 good event photos 2% had main faces this soft, and 2% eyes this shut.
_SOFT_FACE = 13.0
_SHUT_EYES = 0.35
# Family is only called blurred when it plainly is. Of 129 family photos 30 were below
# the limit for others, most of them pleasant and only a little soft; below this none was.
_SOFT_FAMILY = 7.0
# Turned further away than this, a face shows too little to count as somebody shown.
_TURNED_AWAY = 0.1
# One face's eyes can only be read when it faces the camera. Of 68 event faces with a
# low eye reading, those turned this far to it and below this reading had their eyes
# closed or down almost every time; side-on ones mostly had them open.
_FACING = 0.5
_CLOSED_EYES = 0.5
_EYES_MAX_FACES = 4     # in a bigger group somebody always blinks
# About one face in four is not found. In a small group a missing one is mostly somebody
# who turned away; from this many on it is chance, so three in four count as everybody.
_CROWD = 8
_CROWD_SEEN = 0.75

_FACES_BLURRED = "Faces blurred"
BLANK = "Shows nothing"
_TOO_SHORT = "Too short, probably an accident"
_IN_TRASH = "Deleted on the phone before"       # Android keeps such files for 30 days,
_TRASH_NAME = ".trashed-"                       # with this before their name
EXACT_COPY = "Exact copy"
NOT_FAMILY = "None of your family in it"
PERHAPS_FAMILY = "Somebody in it, not recognised"
NEAR_FAMILY = "Filmed when your family was there"
MAY_BE_FAMILY = "May be your family"

# A video without a known face, this close to a photo or video of the family, often shows
# them from behind: 21 of 48 such phone videos did.
_FILMED_NEAR_SECONDS = 300

# A shot this close to the one it lost to was nearly a coin toss.
_CLOSE_CALL_GAP = 0.02


@dataclass(frozen=True)
class Suggestion:
    verdict: Verdict
    reason: str
    check: bool = False                 # worth the user's look: the app is least sure here
    better_photo_id: Optional[str] = None   # what was kept instead
    clutter: bool = False               # no photo at all: a screenshot, page or graphic


def find_fault(photo: Photo) -> Optional[str]:
    """What is plainly wrong with a photo, in the user's words, or None."""
    if is_low_quality(photo):
        if is_blank(photo):
            return BLANK
        if photo.brightness < 64:
            return "Too dark"
        if photo.brightness > 220:
            return "Too bright"
        return "Blurry"
    if photo.filename.lower().startswith(_TRASH_NAME):
        return _IN_TRASH
    if photo.is_video:
        return _TOO_SHORT if photo.duration < ACCIDENT_SECONDS else None
    if photo.face_count > 0 and 0.0 < photo.face_sharpness < _SOFT_FACE:
        return _FACES_BLURRED
    if (0 < photo.face_count <= _EYES_MAX_FACES and 0.0 < photo.eyes_open_score < _SHUT_EYES
            and (not photo.faces or any(_eyes_closed(face) for face in photo.faces))):
        return "Eyes closed"
    return None


def find_family_fault(photo: Photo, match: FamilyMatch) -> Optional[str]:
    """What is wrong with a photo of the family. How the others look doesn't matter."""
    if is_low_quality(photo) or not match.faces or photo.filename.lower().startswith(_TRASH_NAME):
        return find_fault(photo)
    if all(0.0 < face.sharpness < _SOFT_FAMILY for face in match.faces):
        return "Family blurred"
    if len(match.faces) <= _EYES_MAX_FACES and any(
            _eyes_closed(face) and face.eyes_open < _SHUT_EYES for face in match.faces):
        return "Family’s eyes closed"
    return None


def is_shown(face: Face) -> bool:
    """Whether a photo really shows this person: not a blur, a covered face or the back of a head."""
    if 0.0 < face.sharpness < _SOFT_FAMILY:
        return False
    if face.eyes_open is None:
        return face.sharpness <= 0.0    # never measured, so nothing is known against it
    return (face.frontal or 0.0) >= _TURNED_AWAY


def _eyes_closed(face: Face) -> bool:
    return (face.eyes_open is not None and face.eyes_open < _CLOSED_EYES
            and (face.frontal or 0.0) >= _FACING)


def find_face_problem(face: Face) -> Optional[str]:
    """What is wrong with one main face, in the user's words, or None."""
    if not face.main:
        return None
    if 0.0 < face.sharpness < _SOFT_FACE:
        return "not sharp"
    if face.eyes_open is None:
        return "not clearly visible"
    if _eyes_closed(face):
        return "eyes closed or down"
    return None


def explain(photo: Photo, suggestion: Optional[Suggestion]) -> str:
    """Why a photo is kept or set aside, in the user's words."""
    if photo.user_override or (suggestion and photo.verdict != suggestion.verdict):
        return "Your choice"
    return suggestion.reason if suggestion else ""


def _taken_at(photo: Photo) -> Optional[float]:
    if not photo.exif_datetime:
        return None
    try:
        taken = datetime.fromisoformat(photo.exif_datetime).replace(tzinfo=None)
    except ValueError:
        return None
    return (taken - datetime(1970, 1, 1)).total_seconds()


def _sent_as(photo: Photo) -> Optional[tuple[str, int]]:
    """The day a picture without a time was sent, and its number that day."""
    name = _SENT_NAME.match(photo.filename)
    return (name[1], int(name[2])) if name else None


class _Moments:
    """The kept shot of every moment, findable by time without comparing them all."""

    def __init__(self, rules: _Rules, family: Optional[Mapping[str, FamilyMatch]] = None):
        self._rules = rules
        self._people = {i: match.people for i, match in (family or {}).items() if match.people}
        self._by_slot: dict[int, list[tuple[float, Photo]]] = {}
        self._by_day: dict[str, list[tuple[int, Photo]]] = {}      # sent pictures without a time

    def add(self, photo: Photo) -> None:
        taken, sent = _taken_at(photo), _sent_as(photo)
        if taken is None:
            if sent is not None:
                self._by_day.setdefault(sent[0], []).append((sent[1], photo))
            return
        slot = int(taken // self._rules.window_seconds)
        self._by_slot.setdefault(slot, []).append((taken, photo))

    def find(self, photo: Photo) -> Optional[Photo]:
        """The kept shot nearest in time that shows the same moment as `photo`."""
        near = self.near(photo)
        return min(near, key=lambda n: n[:2])[2] if near else None

    def near(self, photo: Photo) -> list[tuple[float, str, Photo]]:
        """Every shot of the same moment, with how far apart they are."""
        taken = _taken_at(photo)
        if taken is None:
            return self._near_sent(photo)
        slot = int(taken // self._rules.window_seconds)
        return [
            (abs(taken - other_taken), other.filepath, other)
            for s in (slot - 1, slot, slot + 1)
            for other_taken, other in self._by_slot.get(s, ())
            if abs(taken - other_taken) <= self._rules.window_seconds
            and self._alike(photo, other, abs(taken - other_taken))
        ]

    def _near_sent(self, photo: Photo) -> list[tuple[float, str, Photo]]:
        """The same for a picture that only has its place in the order of sending."""
        sent = _sent_as(photo)
        if sent is None or not photo.phash:
            return []
        return [
            (abs(number - sent[1]), other.filepath, other) for number, other in self._by_day.get(sent[0], ())
            if abs(number - sent[1]) <= _SENT_NEAR and other.phash
            and hamming_distance(photo.phash, other.phash) <= min(_SENT_ALIKE, self._rules.alike)]

    def _alike(self, a: Photo, b: Photo, seconds_apart: float) -> bool:
        rules = _OTHERS_ALIKE if self._rules.alike >= 64 and self._shows_others(a, b) else self._rules
        limit = rules.alike if seconds_apart <= _BURST_SECONDS else rules.alike_later
        if limit >= 64:
            return True
        return bool(a.phash and b.phash and hamming_distance(a.phash, b.phash) <= limit)

    def _shows_others(self, a: Photo, b: Photo) -> bool:
        ours, theirs = self._people.get(a.id), self._people.get(b.id)
        return bool(ours and theirs and ours != theirs)


def _share_seen(photos: list[Photo], people: Mapping[str, int], rules: _Rules,
                in_picture: Mapping[str, int],
                family: Optional[Mapping[str, FamilyMatch]] = None) -> dict[str, float]:
    """How many of the people of its moment each photo shows, 0 to 1, by photo id.

    `people` is how many faces that matter each photo shows, `in_picture` how many it
    shows at all: when one friend leans into the front, those behind are still there.
    In a series somebody looks away or steps out, and the faces left can still score
    well; people want the shot with everybody in it. On 34 series this keeps a shot
    marked best in 30 instead of 27, and in 21 instead of 12 when keeping only the best
    (4 series labelled by the user, 30 by Claude).
    """
    moments = _Moments(rules, family)
    groups: dict[str, int] = {}
    for photo in photos:
        moments.add(photo)
        if photo.cluster_id:
            groups[photo.cluster_id] = max(groups.get(photo.cluster_id, 0), people[photo.id])
    shares = {}
    for photo in photos:
        most = max([people[photo.id], groups.get(photo.cluster_id or "", 0)]
                   + [people[other.id] for _, _, other in moments.near(photo)])
        everybody = most if most < _CROWD else most * _CROWD_SEEN
        here = max(people[photo.id], in_picture.get(photo.id, 0))
        shares[photo.id] = min(1.0, here / everybody) if most else 1.0
    return shares


def suggest(photos: Iterable[Photo], amount: Amount = Amount.BALANCED,
            family: Optional[Mapping[str, FamilyMatch]] = None) -> dict[str, Suggestion]:
    """A suggestion for every photo, by photo id.

    With `family` only photos of the user's family are kept, each judged by how the
    family looks in it. A photo they may be in is treated as theirs and shown to the user.

    It depends only on the photos, not on what the user decided meanwhile: keeping
    one more shot must never make the app quietly drop another. Unreadable files
    are left undecided so they are never moved unseen.
    """
    rules = _RULES[amount]
    result, ranked = _suggest(list(photos), rules, family)
    if rules.drop_below > 0.0:
        _drop_weakest(ranked, result, rules.drop_below)
        # Left over on a day without a sure photo of them: seldom among the best, so the user decides.
        for photo in ranked:
            if result[photo.id].verdict == Verdict.KEEP and result[photo.id].reason == MAY_BE_FAMILY:
                result[photo.id] = replace(result[photo.id], verdict=Verdict.ARCHIVE)
    return result


class Numbered(NamedTuple):
    """Suggestions that keep a number of photos the user asked for."""
    suggestions: dict[str, Suggestion]
    possible: int       # how many photos were good enough to choose from
    events: int         # how many events those come from


def suggest_number(photos: Iterable[Photo], count: int,
                   family: Optional[Mapping[str, FamilyMatch]] = None) -> Numbered:
    """Keep the best `count` photos, every event with its share and at least one (FEAT-20).

    It starts from the strictest choice that still has enough, so that a small number
    means different moments and not five shots of one. Videos are not counted: which of
    them to keep is decided as always.
    """
    everything = list(photos)
    for amount in (Amount.BEST, Amount.BALANCED, Amount.MORE):
        result, ranked = _suggest(everything, replace(_RULES[amount], drop_below=0.0), family)
        events = _kept_by_event(ranked, result)
        possible = sum(map(len, events.values()))
        if possible >= count:
            break
    for event, room in _share_out(count, {event: len(kept) for event, kept in events.items()}).items():
        for photo in events[event][room:]:
            result[photo.id] = Suggestion(Verdict.ARCHIVE, "Not among the best of the number you chose")
    return Numbered(result, possible, len(events))


def _share_out(count: int, sizes: Mapping[Optional[str], int]) -> dict[Optional[str], int]:
    """How many photos each event may keep: one, and of the others in proportion to its size.
    With fewer photos than events the largest events get one."""
    if count < len(sizes):
        chosen = set(sorted(sizes, key=lambda e: -sizes[e])[:max(0, count)])
        return {event: int(event in chosen) for event in sizes}
    spare = sum(sizes.values()) - len(sizes)
    extra = min(count - len(sizes), spare)
    exact = {event: (size - 1) * extra / spare if spare else 0.0 for event, size in sizes.items()}
    rooms = {event: 1 + int(share) for event, share in exact.items()}
    left = len(sizes) + extra - sum(rooms.values())
    for event in sorted(exact, key=lambda e: int(exact[e]) - exact[e])[:left]:
        rooms[event] += 1
    return rooms


def _suggest(everything: list[Photo], rules: _Rules, family: Optional[Mapping[str, FamilyMatch]],
             ) -> tuple[dict[str, Suggestion], list[Photo]]:
    """The suggestions before the weakest are dropped, and the photos from best to weakest."""
    clutter = {p.id for p in everything if _is_clutter(p, family)}
    photos = [p for p in everything if not p.is_video and p.id not in clutter]
    outings = {p.event_id for p in everything if family is not None and p.exif_datetime and p.id in family}
    times = sorted(t for p in everything if family is not None and p.id in family and family[p.id].sure
                   and (t := _taken_at(p)) is not None)
    result = _suggest_videos([p for p in everything if p.is_video], family, outings - {None}, times)
    result.update({p.id: Suggestion(Verdict.ARCHIVE, name_clutter(p.filepath), clutter=True)
                   for p in everything if p.id in clutter})
    moments = _Moments(rules, family)
    group_best: dict[str, Photo] = {}       # near-identical group -> its kept shot
    faulty: list[tuple[Photo, str]] = []
    score = {p.id: p.quality_score for p in photos} if family is None else {
        p.id: judge_family_photo(p, family[p.id]) for p in photos if p.id in family}
    judged = [p for p in photos if p.id in score]
    main = {p.id: [face for face in p.faces if face.main] for p in judged}
    # Within a moment the scene is the same and the people make the difference. On 109
    # moments picked by eye, judging them by their faces for everyone too, not only for
    # the family, keeps a good shot in 103 instead of 87 (with is_shown and the soft
    # faces below). Those moments were used for tuning: on 20 other bursts it is 15 both
    # ways, and 17 instead of 15 when keeping more. Where people look, read from their
    # eyes, was tried too and made no set better.
    value = score if family is not None else {p.id: judge_people(p, main[p.id]) for p in judged}
    seen = _share_seen(
        judged,
        {p.id: sum(map(is_shown, main[p.id] if family is None else family[p.id].faces)) for p in judged},
        rules,
        {p.id: sum(map(is_shown, p.faces)) for p in judged} if family is None else {},
        family)
    # Only for choosing within a moment; a photo that is perhaps of the family stays below zero.
    in_moment = {i: v * seen[i] if v > 0.0 else v for i, v in value.items()}

    def stand_for_moment(photo: Photo) -> None:
        if photo.cluster_id:
            group_best.setdefault(photo.cluster_id, photo)
        moments.add(photo)

    def kept_instead(photo: Photo) -> Optional[Photo]:
        same_group = group_best.get(photo.cluster_id) if photo.cluster_id else None
        if same_group is not None:
            return same_group
        return moments.find(photo)

    def set_aside_for(photo: Photo, better: Photo, fault: Optional[str]) -> Suggestion:
        if photo.sha256 and photo.sha256 == better.sha256:
            return Suggestion(Verdict.ARCHIVE, EXACT_COPY, better_photo_id=better.id)
        close = (fault is None
                 and photo.cluster_id != better.cluster_id
                 and in_moment[better.id] - in_moment[photo.id] <= _CLOSE_CALL_GAP)
        reason = fault or ("Almost as good" if close else "Better shot kept")
        return Suggestion(Verdict.ARCHIVE, reason, close, better.id)

    def by(values: Mapping[str, float]) -> list[Photo]:
        return sorted(photos, key=lambda p: (-values.get(p.id, 0.0), -score.get(p.id, 0.0), p.filepath))

    for photo in by(in_moment):
        if photo.sharpness <= 0.0 and photo.brightness <= 0.0:
            result[photo.id] = Suggestion(Verdict.REVIEW, "Can't be read", check=True)
            continue
        match = None
        if family is not None:
            match = family.get(photo.id)
            if match is None:
                result[photo.id] = Suggestion(Verdict.ARCHIVE, NOT_FAMILY)
                continue
        fault = find_family_fault(photo, match) if match else find_fault(photo)
        if fault == BLANK:
            # Nothing to choose or to check, and it stands for no moment.
            result[photo.id] = Suggestion(Verdict.ARCHIVE, BLANK)
            continue
        if fault:
            faulty.append((photo, fault))   # only once the good shots are placed
            continue
        better = kept_instead(photo)
        if better is not None:
            result[photo.id] = set_aside_for(photo, better, None)
        else:
            unsure = match is not None and not match.sure
            result[photo.id] = Suggestion(
                Verdict.KEEP, MAY_BE_FAMILY if unsure else "Best of its moment", check=unsure)
            stand_for_moment(photo)

    for photo, fault in faulty:
        better = kept_instead(photo)
        if better is not None:
            result[photo.id] = set_aside_for(photo, better, fault)
        elif rules.drop_below <= 0.0 and fault == _FACES_BLURRED and photo.face_sharpness >= _SOFT_FAMILY:
            # Only a little soft, and nothing better shows this moment. Of 32 such photos
            # looked at by eye most were worth having, so the user decides.
            result[photo.id] = Suggestion(Verdict.KEEP, f"{fault}, only shot", check=True)
            stand_for_moment(photo)
        elif rules.drop_faulty or is_low_quality(photo):
            # The only shot of its moment: set aside, but let the user see it.
            result[photo.id] = Suggestion(Verdict.ARCHIVE, f"{fault}, only shot", check=True)
            stand_for_moment(photo)
        else:
            result[photo.id] = Suggestion(Verdict.KEEP, f"{fault}, only shot", check=True)
            stand_for_moment(photo)

    return result, by(score)


def _is_clutter(photo: Photo, family: Optional[Mapping[str, FamilyMatch]]) -> bool:
    """Whether this is no photo. A picture with the family in it is one, unless it is a screenshot."""
    if photo.clutter <= 0:
        return False
    match = family.get(photo.id) if family is not None else None
    return match is None or not match.sure or is_screenshot(photo.filepath)


def _suggest_videos(videos: list[Photo], family: Optional[Mapping[str, FamilyMatch]],
                    outings: set[str], family_times: Sequence[float]) -> dict[str, Suggestion]:
    """Keep every video but copies, accidents, those that show nothing and, with `family`,
    those without them. Which of two different videos is better is for the user to say.

    In a video people are often far away or turned round. If somebody unknown is in one
    taken on an outing (event) the family was on, or anything was filmed within minutes
    of them, the user is asked to look. However short, a video with them is no accident.
    """
    result: dict[str, Suggestion] = {}
    kept: dict[str, Photo] = {}     # group, or content -> the copy that is kept
    for video in sorted(videos, key=best_first):
        if video.sharpness <= 0.0 and video.brightness <= 0.0:
            result[video.id] = Suggestion(Verdict.REVIEW, "Can't be read", check=True)
            continue
        better = kept.get(video.sha256 or "") or kept.get(video.cluster_id or "")
        match = family.get(video.id) if family is not None else None
        if better is not None:
            reason = EXACT_COPY if video.sha256 and video.sha256 == better.sha256 else "Smaller copy of a video"
            result[video.id] = Suggestion(Verdict.ARCHIVE, reason, better_photo_id=better.id)
            continue
        kept.update({key: video for key in (video.sha256, video.cluster_id) if key})
        fault = find_fault(video)
        if family is not None and match is None:
            reason = NOT_FAMILY
            if not fault and video.faces and video.event_id in outings:
                reason = PERHAPS_FAMILY
            elif not fault and _is_near(_taken_at(video), family_times):
                reason = NEAR_FAMILY
            result[video.id] = Suggestion(Verdict.ARCHIVE, reason, check=reason != NOT_FAMILY)
        elif fault and not (fault == _TOO_SHORT and match is not None and match.sure):
            result[video.id] = Suggestion(Verdict.ARCHIVE, fault, check=True)
        elif match is not None and not match.sure:
            result[video.id] = Suggestion(Verdict.KEEP, MAY_BE_FAMILY, check=True)
        else:
            result[video.id] = Suggestion(Verdict.KEEP, "Video")
    return result


def _is_near(taken: Optional[float], times: Sequence[float]) -> bool:
    """Whether one of the sorted `times` is within minutes of `taken`."""
    if taken is None:
        return False
    after = bisect_left(times, taken - _FILMED_NEAR_SECONDS)
    return after < len(times) and times[after] <= taken + _FILMED_NEAR_SECONDS


def _drop_weakest(ranked: list[Photo], result: dict[str, Suggestion], share: float) -> None:
    """Set aside the weakest `share` of what each event keeps, never all of it."""
    for kept in _kept_by_event(ranked, result).values():
        for photo in kept[len(kept) - int(len(kept) * share):]:
            result[photo.id] = Suggestion(Verdict.ARCHIVE, "Weaker than others that day")


def _kept_by_event(ranked: list[Photo], result: Mapping[str, Suggestion]) -> dict[Optional[str], list[Photo]]:
    """The photos kept from each event, best first."""
    events: dict[Optional[str], list[Photo]] = {}
    for photo in ranked:
        suggestion = result.get(photo.id)
        if suggestion and suggestion.verdict == Verdict.KEEP:
            events.setdefault(photo.event_id, []).append(photo)
    return events


def apply_suggestions(photos: Iterable[Photo], suggestions: dict[str, Suggestion]) -> None:
    """Set each photo's verdict to what was suggested, unless the user decided."""
    for photo in photos:
        suggestion = suggestions.get(photo.id)
        if suggestion is not None and not photo.user_override:
            photo.verdict = suggestion.verdict
