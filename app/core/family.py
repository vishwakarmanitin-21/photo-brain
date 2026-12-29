"""Which photos of a folder is the user's family in, and how do they look there?

FEAT-08 finds them: faces are grouped into people, the user points out family once,
and every photo is then "in it", "may be in it" or "not in it". RANK-11 judges a photo
by those faces only. Pure logic: no Qt, no files.
"""
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable, Mapping, Optional

import numpy as np

from app.core.hashing import hamming_distance
from app.core.known_people import KnownPerson
from app.core.models import Face, Photo
from app.core.people import (
    JOIN, PRINT_SIZE, centres_of, find_shared_part, group_faces, likeness, without_shared_part,
)

# A group this much like a known person is ticked for the user; one a little less like
# them is only suggested. Between two parts of a wedding, people scored 0.48 or more
# against themselves; of 1,400 comparisons with others 1% passed 0.35.
_RECOGNISED = 0.45
_LOOK_ALIKE = 0.35

# People this alike who are never in one photo are probably one person: side-on, in
# sunglasses, in coloured light. In five events this found 5 such groups of one of four
# people and no wrong one; somebody else, as alike, was in 45 of 57 photos together with them.
_SAME_PERSON = 0.37
_SAME_PERSON_ELSEWHERE = 0.40       # compared with their photos from other folders
_TOGETHER = 0.1                     # share of photos; faces are sometimes mixed up

# A face that is in no family group may still be family: very like them, or fairly
# like them and like nobody else. On 141 photos of two people this sent 17 of the 22
# photos their groups missed to the user's check, and about 4% of unrelated ones.
_MAY_BE = 0.42
_MAY_BE_NOBODY_ELSE = 0.28
_SOMEBODY = 3       # photos somebody must be in to count as "somebody else"

# A shot this close before or after one of the family, and this alike, probably has
# them too: turned away, hidden, or too small to find.
_NEIGHBOUR_SECONDS = 10
_NEIGHBOUR_ALIKE = 16

_COMPARED = 200     # of somebody's faces, evenly spread over the folder; more adds only time

_SAME_FACE = 0.98   # an example this alike came from the same picture


@dataclass(frozen=True)
class FamilyMatch:
    """What a photo has to do with the family. No match at all means: not in it."""
    sure: bool
    faces: tuple[Face, ...] = ()    # the family's faces in it, if they were found


@dataclass(frozen=True)
class Person:
    """Somebody in the folder, not necessarily all of their photos."""
    number: int
    photo_ids: tuple[str, ...]
    examples: tuple[tuple[str, Face], ...]      # up to three faces to show, clearest first
    is_family: bool = False         # recognised as family from what the user said before


def judge_family_face(face: Face) -> float:
    """How well one family member comes out, 0 to 1.

    Size, focus, open eyes, facing the camera and a smile. Against an earlier split
    by eye of 125 photos into best and rest, this put the better one of a pair first
    90% of the time; the whole-photo score did 63%, face size alone 75%.
    """
    size = min(1.0, math.sqrt(face.width * face.height * 1.5) / 0.15)
    focus = min(1.0, math.log(face.sharpness + 1.0) / math.log(301.0))
    return (0.25 * size + 0.25 * focus + 0.20 * (face.eyes_open or 0.0)
            + 0.20 * (face.frontal or 0.0) + 0.10 * (face.smile or 0.0))


def judge_family_photo(photo: Photo, match: FamilyMatch) -> float:
    """The photo's score by how the family looks in it, led by whoever looks worst.

    A photo they may be in stands below every photo they are surely in.
    """
    if not match.faces:
        return photo.quality_score - (0.0 if match.sure else 1.0)
    scores = [judge_family_face(face) for face in match.faces]
    people = 0.7 * min(scores) + 0.3 * sum(scores) / len(scores)
    return 0.8 * people + 0.2 * photo.quality_score - (0.0 if match.sure else 1.0)


def _clearness(face: Face) -> float:
    """How well a face shows who it is."""
    return (0.1 + (face.frontal or 0.0)) * min(1.0, face.sharpness / 100.0) * min(1.0, face.width / 0.04)


def _seconds(photo: Photo) -> Optional[float]:
    try:
        return datetime.fromisoformat(photo.exif_datetime).replace(tzinfo=None).timestamp()
    except (TypeError, ValueError, OSError):
        return None


class FolderPeople:
    """The people in one folder, grouped once and then asked about."""

    def __init__(self, photos: Iterable[Photo], prints: Mapping[str, bytes],
                 known: Iterable[KnownPerson] = ()):
        self._photos = list(photos)
        self._known = list(known)
        vectors, self._photo_of, self._faces = [], [], []
        for number, photo in enumerate(self._photos):
            found = np.frombuffer(prints.get(photo.id, b""), np.float32).reshape(-1, PRINT_SIZE)
            if len(found) != len(photo.faces):
                continue
            for face, vector in zip(photo.faces, found):
                if vector.any():    # all zeros: the face could not be described
                    vectors.append(vector)
                    self._photo_of.append(number)
                    self._faces.append(face)
        raw = np.array(vectors, dtype=np.float32).reshape(-1, PRINT_SIZE)
        clearness = [_clearness(face) for face in self._faces]
        self._vectors = without_shared_part(raw, find_shared_part(raw, self._photo_of, clearness))
        self._groups = group_faces(self._vectors, self._photo_of, clearness)
        self._members: dict[int, np.ndarray] = {
            int(g): np.flatnonzero(self._groups == g) for g in np.unique(self._groups)}
        self._clearness = np.array(clearness)
        self.people = sorted(
            (self._describe(g) for g in self._members),
            key=lambda p: (-len(p.photo_ids), p.number))

    # ── who is here ──
    def _describe(self, group: int) -> Person:
        members = self._members[group]
        ids = tuple(self._photos[n].id for n in sorted({self._photo_of[i] for i in members}))
        clearest = members[np.argsort(-self._clearness[members], kind="stable")]
        # The clearest face, and two less clear ones that would show a mixed-up group.
        shown = dict.fromkeys(int(clearest[k]) for k in (0, len(clearest) // 3, 2 * len(clearest) // 3))
        known = self._known_as(group)
        return Person(group, ids, tuple((self._photos[self._photo_of[i]].id, self._faces[i]) for i in shown),
                      is_family=known is not None and known.is_family)

    def _known_as(self, group: int) -> Optional[KnownPerson]:
        """The known person this group is most like, if it is enough like them."""
        vectors = self._vectors[self._members[group]]
        scored = [(float(likeness(vectors, person.examples).mean()), -person.id, person) for person in self._known]
        if not scored:
            return None
        score, _, person = max(scored, key=lambda s: s[:2])
        return person if score >= _RECOGNISED else None

    def family(self) -> set[int]:
        """The people recognised as family."""
        return {person.number for person in self.people if person.is_family}

    def look_alikes(self, chosen: Iterable[int]) -> list[int]:
        """People not chosen who look like somebody chosen, most alike first.

        Often the same person again: side-on, in sunglasses, or as a child.
        """
        chosen = set(chosen) & set(self._members)
        found: dict[int, float] = {}
        for one in chosen:
            alike = self._apart_and_alike(self._looks_of(one), {one}, chosen, _LOOK_ALIKE)
            for other, score in alike.items():
                found[other] = max(score, found.get(other, 0.0))
        return sorted(found, key=lambda g: (-found[g], g))

    def _looks_of(self, person: int) -> np.ndarray:
        """How somebody looks here, to compare others with."""
        members = self._members[person]
        if len(members) > _COMPARED:
            members = members[np.linspace(0, len(members) - 1, _COMPARED).astype(int)]
        return self._vectors[members]

    def _apart_and_alike(self, examples: np.ndarray, person: set[int], chosen: set[int],
                         bar: float) -> dict[int, float]:
        """Who else is at least this much like the examples, and how much, leaving out
        those in photos together with `person`: they can't be the same."""
        photo_of = np.array(self._photo_of)
        size = np.bincount(self._groups)
        alike = np.bincount(self._groups, likeness(self._vectors, examples)) / np.maximum(size, 1)
        with_them = np.isin(photo_of, photo_of[np.isin(self._groups, list(person))])
        together = np.bincount(self._groups, with_them)
        fits = (size > 0) & (alike >= bar) & (together <= _TOGETHER * size)
        return {int(g): float(alike[g]) for g in np.flatnonzero(fits) if g not in chosen}

    def _probably_family(self, chosen: set[int]) -> set[int]:
        """People not chosen who are most likely one of the chosen after all."""
        found: set[int] = set()
        for one in chosen:
            found.update(self._apart_and_alike(self._looks_of(one), {one}, chosen, _SAME_PERSON))
        known = {g: self._known_as(g) for g in chosen}
        for person in self._known:
            if person.is_family and len(person.examples):
                here = {g for g, who in known.items() if who is person}
                found.update(self._apart_and_alike(person.examples, here, chosen, _SAME_PERSON_ELSEWHERE))
        return found

    # ── what the user said ──
    def learn(self, chosen: Iterable[int]) -> tuple[list[KnownPerson], list[tuple[bool, np.ndarray]]]:
        """(changed, added) known people after the user chose their family here."""
        chosen = set(chosen) & set(self._members)
        examples = {person.id: person.examples for person in self._known}
        is_family = {person.id: person.is_family for person in self._known}
        added: list[tuple[bool, np.ndarray]] = []
        for group, members in self._members.items():
            known = self._known_as(group)
            if group in chosen:
                clear = members[np.argsort(-self._clearness[members], kind="stable")]
                vectors = self._vectors[clear]
                if known is not None and known.is_family:
                    old = examples[known.id]
                    new = vectors[(vectors @ old.T).max(axis=1) < _SAME_FACE] if len(old) else vectors
                    examples[known.id] = np.concatenate([old, new])
                    continue
                if known is not None:       # said "not family" before, now it is
                    examples[known.id] = self._without(examples[known.id], vectors)
                added.append((True, vectors))
            elif known is not None and known.is_family:
                # Ticked before and no longer: forget these faces. If they are still
                # taken for family then, remember that they are not.
                vectors = self._vectors[members]
                left = self._without(examples[known.id], vectors)
                examples[known.id] = left
                if len(left) and float(likeness(vectors, left).mean()) >= _RECOGNISED:
                    added.append((False, vectors))
        changed = [KnownPerson(i, is_family[i], examples[i]) for i in examples
                   if examples[i] is not next(p.examples for p in self._known if p.id == i)]
        return changed, added

    @staticmethod
    def _without(examples: np.ndarray, vectors: np.ndarray) -> np.ndarray:
        return examples[(examples @ vectors.T).max(axis=1) < _SAME_FACE] if len(examples) else examples

    def use(self, known: Iterable[KnownPerson]) -> None:
        """Recognise people again after what is known changed."""
        self._known = list(known)
        recognised = {g: self._known_as(g) for g in self._members}
        self.people = [replace(p, is_family=bool(recognised[p.number] and recognised[p.number].is_family))
                       for p in self.people]

    # ── which photos ──
    def matches(self, chosen: Iterable[int]) -> dict[str, FamilyMatch]:
        """By photo id, every photo the chosen people are in or may be in."""
        chosen = set(chosen) & set(self._members)
        if not chosen:
            return {}
        surely = np.isin(self._groups, list(chosen))
        sure = self._by_photo(surely)
        maybe = {n: faces for n, faces in self._by_photo(self._may_be(chosen, surely)).items() if n not in sure}
        result = {self._photos[n].id: FamilyMatch(True, faces) for n, faces in sure.items()}
        result.update((self._photos[n].id, FamilyMatch(False, faces)) for n, faces in maybe.items())
        for photo in self._neighbours(sure):
            result.setdefault(photo.id, FamilyMatch(False))
        return result

    def _may_be(self, chosen: set[int], surely: np.ndarray) -> np.ndarray:
        like_family = likeness(self._vectors, np.concatenate([self._looks_of(one) for one in chosen]))
        others = [g for g, members in self._members.items() if g not in chosen
                  and len({self._photo_of[i] for i in members}) >= _SOMEBODY]
        somebody_else = np.zeros(len(self._vectors), dtype=bool)
        if others:
            directions = centres_of(self._vectors, self._groups)[others]
            somebody_else = (self._vectors @ directions.T).max(axis=1) >= JOIN
        return ~surely & (np.isin(self._groups, list(self._probably_family(chosen)))
                          | (like_family >= _MAY_BE)
                          | ((like_family >= _MAY_BE_NOBODY_ELSE) & ~somebody_else))

    def _by_photo(self, wanted: np.ndarray) -> dict[int, tuple[Face, ...]]:
        found: dict[int, list[Face]] = defaultdict(list)
        for i in np.flatnonzero(wanted):
            found[self._photo_of[i]].append(self._faces[i])
        return {number: tuple(faces) for number, faces in found.items()}

    def _neighbours(self, sure: Mapping[int, object]) -> list[Photo]:
        """Photos taken moments before or after one of the family, showing the same scene."""
        slots: dict[int, list[tuple[float, Photo]]] = defaultdict(list)
        for number in sure:
            taken = _seconds(self._photos[number])
            if taken is not None:
                slots[int(taken // _NEIGHBOUR_SECONDS)].append((taken, self._photos[number]))
        clusters = {self._photos[n].cluster_id for n in sure} - {None}
        found = []
        for number, photo in enumerate(self._photos):
            if number in sure:
                continue
            taken = _seconds(photo)
            near = [] if taken is None or not photo.phash else [
                other for slot in range(-1, 2)
                for other_taken, other in slots.get(int(taken // _NEIGHBOUR_SECONDS) + slot, ())
                if abs(taken - other_taken) <= _NEIGHBOUR_SECONDS and other.phash
                and hamming_distance(photo.phash, other.phash) <= _NEIGHBOUR_ALIKE]
            if near or photo.cluster_id in clusters:
                found.append(photo)
        return found
