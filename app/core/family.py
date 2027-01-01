"""Which photos of a folder is the user's family in, and how do they look there?

FEAT-08 finds them: faces are grouped into people, the user points out family once,
and every photo is then "in it", "may be in it" or "not in it". RANK-11 judges a photo
by those faces only. Pure logic: no Qt, no files.
"""
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable, Mapping, Optional, Sequence

import numpy as np

from app.core.hashing import hamming_distance
from app.core.known_people import KnownPerson, same_name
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
# them too: turned away, hidden, or too small to find. And a face nobody recognised is
# probably theirs if most people photographed in those minutes were family; at a wedding
# they are not. In a phone's 2,100 photos the two find 27 of the 93 that the faces alone
# missed and that show the family or may do, and 24 others to look at.
_NEIGHBOUR_SECONDS = 20
_NEIGHBOUR_ALIKE = 24
_AROUND_SECONDS = 300
_MOSTLY_FAMILY = 0.5

_COMPARED = 200     # of somebody's faces, evenly spread over the folder; more adds only time

_SAME_FACE = 0.98   # an example this alike came from the same picture


@dataclass(frozen=True)
class FamilyMatch:
    """What a photo has to do with the family. No match at all means: not in it."""
    sure: bool
    faces: tuple[Face, ...] = ()    # the family's faces in it, if they were found
    people: frozenset[str] = frozenset()    # who is surely in it; empty if not known


@dataclass(frozen=True)
class Person:
    """Somebody in the folder, not necessarily all of their photos."""
    number: int
    photo_ids: tuple[str, ...]
    examples: tuple[tuple[str, Face], ...]      # up to three faces to show, clearest first
    is_family: bool = False         # recognised as family from what the user said before
    name: str = ""                  # what the user called them then
    is_stranger: bool = False       # recognised as somebody the user said is not family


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
    return judge_people(photo, match.faces) - (0.0 if match.sure else 1.0)


def judge_people(photo: Photo, faces: Sequence[Face]) -> float:
    """How good a photo of these people it is, led by whoever looks worst."""
    if not faces:
        return photo.quality_score
    scores = [judge_family_face(face) for face in faces]
    people = 0.7 * min(scores) + 0.3 * sum(scores) / len(scores)
    return 0.8 * people + 0.2 * photo.quality_score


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
        self._photos_with = {g: {self._photo_of[i] for i in members} for g, members in self._members.items()}
        self._who = self._find_known()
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
        return self._recognise(Person(
            group, ids, tuple((self._photos[self._photo_of[i]].id, self._faces[i]) for i in shown)))

    def _recognise(self, person: Person) -> Person:
        known = self._known_as(person.number)
        return replace(person, is_family=known is not None and known.is_family,
                       name=known.name if known else "", is_stranger=known is not None and not known.is_family)

    def _known_as(self, group: int) -> Optional[KnownPerson]:
        """The known person this group was recognised as."""
        return self._who.get(group)

    def _find_known(self) -> dict[int, KnownPerson]:
        """By group, the known person it is most like, if it is enough like them.

        Whoever stands beside somebody recognised with more certainty is not them again,
        but a sister perhaps. In nine folders this took out the 3 relatives among the 18
        smaller groups recognised, and nobody else.
        """
        scored = []
        for group, members in self._members.items():
            for person in self._known:
                score = float(likeness(self._vectors[members], person.examples).mean())
                if score >= _RECOGNISED:
                    scored.append((-score, group, person.id, person))
        found: dict[int, KnownPerson] = {}
        for _, group, _, person in sorted(scored, key=lambda s: s[:3]):
            if group not in found and not (person.is_family and any(
                    who is person and self.seen_together(group, other) for other, who in found.items())):
                found[group] = person
        return found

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

    def named_faces(self) -> dict[str, dict[Face, str]]:
        """By photo id, the faces of family members with a name, and that name."""
        found: dict[str, dict[Face, str]] = defaultdict(dict)
        for person in self.people:
            if person.is_family and person.name:
                for i in self._members[person.number]:
                    found[self._photos[self._photo_of[i]].id][self._faces[i]] = person.name
        return dict(found)

    def numbered_faces(self) -> dict[str, dict[Face, int]]:
        """By photo id, a number for each face; one person's faces have the same one."""
        found: dict[str, dict[Face, int]] = defaultdict(dict)
        for group, members in self._members.items():
            for i in members:
                found[self._photos[self._photo_of[i]].id][self._faces[i]] = group
        return dict(found)

    def known_names(self) -> list[str]:
        """What the user calls their family, also those not seen here."""
        return [p.name for p in self._known if p.is_family and p.name]

    def seen_together(self, one: int, other: int) -> bool:
        """In photos side by side, so two different people."""
        first, second = self._photos_with[one], self._photos_with[other]
        return len(first & second) > _TOGETHER * min(len(first), len(second))

    def likely_names(self, person: int, names: Mapping[int, str]) -> list[str]:
        """Who of the family this may be too, most alike first. `names` are the people
        named in this folder; whoever stands beside this person is somebody else."""
        looks, scores, somebody_else = self._looks_of(person), {}, set()
        for other, name in names.items():
            if other == person or not name or other not in self._members:
                continue
            if self.seen_together(person, other):
                somebody_else.add(name.casefold())
            scores[name] = max(scores.get(name, 0.0), float(likeness(looks, self._looks_of(other)).mean()))
        for known in self._known:
            if known.is_family and known.name and len(known.examples):
                scores[known.name] = max(scores.get(known.name, 0.0), float(likeness(looks, known.examples).mean()))
        return [name for name, score in sorted(scores.items(), key=lambda s: (-s[1], s[0]))
                if score >= _LOOK_ALIKE and name.casefold() not in somebody_else]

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
        # Somebody recognised and not chosen was left out on purpose.
        wanted = {id(who) for who in known.values()}
        return {g for g in found if self._known_as(g) is None or id(self._known_as(g)) in wanted}

    # ── what the user said ──
    def learn(self, chosen: Iterable[int], names: Optional[Mapping[int, str]] = None,
              renamed: Optional[Mapping[str, str]] = None, strangers: Iterable[int] = (),
              ) -> tuple[list[KnownPerson], list[KnownPerson]]:
        """(changed, added) known people after the user said who is who here.

        Two people given one name become one person. `names` that differ from what
        somebody was recognised as mean it was somebody else, unless it is `renamed`.
        """
        chosen, strangers = set(chosen) & set(self._members), set(strangers)
        names = {p.number: p.name for p in self.people} | dict(names or {})
        now = {person.id: person for person in self._known}
        for old, new in (renamed or {}).items():
            now.update({i: replace(p, name=new) for i, p in now.items() if p.is_family and same_name(p.name, old)})
        added: list[KnownPerson] = []
        for group in (person.number for person in self.people):
            members, known = self._members[group], self._known_as(group)
            known = now[known.id] if known is not None else None
            if group in chosen:
                vectors = self._vectors[members[np.argsort(-self._clearness[members], kind="stable")]]
                name = names.get(group, "")
                namesake = next((p for p in now.values() if name and p.is_family and same_name(p.name, name)), None)
                if known is not None and known.is_family and (namesake is None and not known.name or not name):
                    now[known.id] = replace(self._with(known, vectors), name=known.name or name)
                    continue
                if known is not None and known is not namesake:
                    if known.is_family and not known.name:      # had no name so far: the namesake all along
                        namesake = self._with(namesake, known.examples)
                        now[known.id] = replace(known, examples=known.examples[:0])
                    else:
                        now[known.id] = replace(known, examples=self._without(known.examples, vectors))
                if namesake is not None:
                    now[namesake.id] = self._with(namesake, vectors)
                    continue
                here = next((n for n, p in enumerate(added) if name and p.is_family and same_name(p.name, name)), None)
                if here is None:
                    added.append(KnownPerson(0, True, vectors, name))
                else:
                    added[here] = self._with(added[here], vectors)
            elif known is not None and known.is_family:
                # Ticked before and no longer: forget these faces. If they are still
                # taken for family then, remember that they are not.
                vectors = self._vectors[members]
                left = self._without(known.examples, vectors)
                now[known.id] = replace(known, examples=left)
                if group in strangers or (len(left) and float(likeness(vectors, left).mean()) >= _RECOGNISED):
                    added.append(KnownPerson(0, False, vectors))
            elif group in strangers and known is None:
                added.append(KnownPerson(0, False, self._vectors[members]))
        return [now[p.id] for p in self._known if now[p.id] is not p], added

    @staticmethod
    def _with(person: KnownPerson, vectors: np.ndarray) -> KnownPerson:
        """The person with these examples too, unless they came from the same pictures."""
        old = person.examples
        new = vectors[(vectors @ old.T).max(axis=1) < _SAME_FACE] if len(old) else vectors
        return replace(person, examples=np.concatenate([old, new])) if len(new) else person

    @staticmethod
    def _without(examples: np.ndarray, vectors: np.ndarray) -> np.ndarray:
        return examples[(examples @ vectors.T).max(axis=1) < _SAME_FACE] if len(examples) else examples

    def use(self, known: Iterable[KnownPerson]) -> None:
        """Recognise people again after what is known changed."""
        self._known = list(known)
        self._who = self._find_known()
        self.people = [self._recognise(p) for p in self.people]

    # ── which photos ──
    def matches(self, chosen: Iterable[int]) -> dict[str, FamilyMatch]:
        """By photo id, every photo the chosen people are in or may be in."""
        chosen = set(chosen) & set(self._members)
        if not chosen:
            return {}
        surely = np.isin(self._groups, list(chosen))
        sure = self._by_photo(surely)
        maybe = {n: faces for n, faces in self._by_photo(self._may_be(chosen, surely)).items() if n not in sure}
        who = self._who_is_in(surely)
        result = {self._photos[n].id: FamilyMatch(True, faces, frozenset(who[n])) for n, faces in sure.items()}
        result.update((self._photos[n].id, FamilyMatch(False, faces)) for n, faces in maybe.items())
        for photo in self._neighbours(sure) + self._unknown_among_family(sure):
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

    def _who_is_in(self, wanted: np.ndarray) -> dict[int, set[str]]:
        """Who these faces are, by photo. One person is often several groups, and a name joins them."""
        found: dict[int, set[str]] = defaultdict(set)
        for i in np.flatnonzero(wanted):
            group = int(self._groups[i])
            known = self._known_as(group)
            found[self._photo_of[i]].add(known.name if known and known.name else str(group))
        return found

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

    def _unknown_among_family(self, sure: Mapping[int, object]) -> list[Photo]:
        """Photos with somebody unknown, taken while mostly family was photographed."""
        with_people = sorted((taken, number in sure) for number, photo in enumerate(self._photos)
                             if (number in sure or photo.faces) and (taken := _seconds(photo)) is not None)
        times = np.array([taken for taken, _ in with_people])
        family_before = np.concatenate([[0], np.cumsum([is_family for _, is_family in with_people])])
        found = []
        for number, photo in enumerate(self._photos):
            taken = _seconds(photo)
            if number in sure or photo.is_video or not photo.faces or taken is None:
                continue
            first = np.searchsorted(times, taken - _AROUND_SECONDS)
            last = np.searchsorted(times, taken + _AROUND_SECONDS, side="right")
            family = family_before[last] - family_before[first]
            if family and family >= _MOSTLY_FAMILY * (last - first - 1):    # without itself
                found.append(photo)
        return found
