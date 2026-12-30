"""Who is who in several shots of one moment, so their faces can stand side by side (FEAT-17).

By name where the family is known, by their face where the folder's people were told
apart, otherwise by where they are: in shots taken seconds apart everybody is in about the
same place, if the camera's own movement is taken out.
Pure logic: no Qt, no files.
"""
import math
from dataclasses import dataclass, field
from statistics import median
from typing import Mapping, Optional, Sequence

from app.core.models import Face, Photo

# How far, in widths of the face, somebody may have moved and still be the same person,
# and how different in size.
_MOVED = 1.6
_GREW = 1.7


@dataclass
class Column:
    """One person: their face in each shot they were found in, by photo id."""
    name: str = ""
    faces: dict[str, Face] = field(default_factory=dict)


def face_columns(photos: Sequence[Photo], names: Mapping[str, Mapping[Face, str]],
                 groups: Optional[Mapping[str, Mapping[Face, int]]] = None) -> list[Column]:
    """A column per person who matters in one of the shots, from left to right.

    By photo id, `names` says whose the faces are where that is known, and `groups` gives
    faces of one person the same number.
    """
    groups = groups or {}
    shown = {p.id: [face for face in p.faces if face.at == p.still_at] for p in photos}
    if not photos:
        return []
    base = max(photos, key=lambda p: len(shown[p.id]))      # who is missing elsewhere is seen here
    columns = [Column(names.get(base.id, {}).get(face, ""), {base.id: face}) for face in shown[base.id]]
    for photo in photos:
        if photo is not base:
            _add(columns, photo.id, shown[photo.id], names.get(photo.id, {}), groups, base.id)
    # Passers-by are shown only if they are somebody in another shot or known by name.
    columns = [c for c in columns if c.name or any(face.main for face in c.faces.values())]
    return sorted(columns, key=lambda c: min((_middle(face)[0], _middle(face)[1]) for face in c.faces.values()))


def _middle(face: Face) -> tuple[float, float]:
    return face.x + face.width / 2, face.y + face.height / 2


def _add(columns: list[Column], photo_id: str, faces: list[Face], names: Mapping[Face, str],
         groups: Mapping[str, Mapping[Face, int]], base_id: str) -> None:
    """Put each face of a shot into the column of the same person, or into a new one."""
    left = list(faces)
    for face in faces:
        same = next((c for c in columns if names.get(face) and c.name == names[face] and photo_id not in c.faces), None)
        if same is not None:
            same.faces[photo_id] = face
            left.remove(face)
    for face in list(left):
        group = groups.get(photo_id, {}).get(face)
        same = None if group is None else next((
            c for c in columns if photo_id not in c.faces and not (c.name and names.get(face))
            and any(groups.get(i, {}).get(f) == group for i, f in c.faces.items())), None)
        if same is not None:
            same.faces[photo_id] = face
            same.name = same.name or names.get(face, "")
            left.remove(face)

    known = [(c, c.faces[base_id]) for c in columns if base_id in c.faces]
    shift = _camera_shift(known, photo_id, left)
    pairs = []
    for number, face in enumerate(left):
        for place, (column, there) in enumerate(known):
            if photo_id in column.faces or (column.name and names.get(face)):
                continue        # taken, or two people with different names
            apart = _apart(face, there, shift)
            if apart is not None:
                pairs.append((apart, number, place))
    used: set[int] = set()
    for _, number, place in sorted(pairs):
        column = known[place][0]
        if number not in used and photo_id not in column.faces:
            column.faces[photo_id] = left[number]
            column.name = column.name or names.get(left[number], "")
            used.add(number)
    columns += [Column(names.get(face, ""), {photo_id: face}) for number, face in enumerate(left) if number not in used]


def _camera_shift(known: list[tuple[Column, Face]], photo_id: str, left: list[Face]) -> tuple[float, float]:
    """How far the whole picture moved between the shots.

    From people matched already if there are any. Otherwise the shift under which most
    faces fall on one another; no movement wins a tie.
    """
    matched = [(c.faces[photo_id], there) for c, there in known if photo_id in c.faces]
    if matched:
        return (median(_middle(a)[0] - _middle(b)[0] for a, b in matched),
                median(_middle(a)[1] - _middle(b)[1] for a, b in matched))
    free = [there for c, there in known if photo_id not in c.faces]
    shifts = [(0.0, 0.0)] + [(_middle(a)[0] - _middle(b)[0], _middle(a)[1] - _middle(b)[1]) for a in left for b in free]

    def fit(shift: tuple[float, float]) -> tuple[int, float]:
        best = [min((d for d in (_apart(face, there, shift) for there in free) if d is not None), default=None) for face in left]
        found = [d for d in best if d is not None]
        return -len(found), sum(found) + 2.0 * math.hypot(*shift)

    return min(shifts, key=fit) if len(shifts) <= 400 else (0.0, 0.0)


def _apart(face: Face, there: Face, shift: tuple[float, float]) -> Optional[float]:
    """How far apart two faces are, in face widths, or None if they are not one person."""
    size, other = math.sqrt(face.width * face.height), math.sqrt(there.width * there.height)
    if not 1 / _GREW <= size / max(other, 1e-6) <= _GREW:
        return None
    (x, y), (x2, y2) = _middle(face), _middle(there)
    apart = math.hypot((x - x2 - shift[0]) / max(face.width, there.width),
                       (y - y2 - shift[1]) / max(face.height, there.height))
    return apart if apart <= _MOVED else None
