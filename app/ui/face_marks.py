"""Boxes over a photo that show which faces were found and what is wrong with them."""
from typing import Mapping, Optional

from PySide6.QtCore import QRectF

from app.core.auto_shortlist import find_face_problem
from app.core.models import Face, Photo
from app.ui.zoom_pan_view import Mark

_FINE, _PROBLEM, _PASSER_BY = "#2E7D32", "#C62828", "#8A8F98"


def face_marks(photo: Photo, names: Optional[Mapping[Face, str]] = None) -> list[Mark]:
    """`names`: who the faces belong to, where that is known."""
    marks = []
    for face in photo.faces:
        if face.at != photo.still_at:
            continue        # seen elsewhere in the video
        problem = find_face_problem(face)
        name = (names or {}).get(face)
        color = _PROBLEM if problem else _FINE if face.main or name else _PASSER_BY
        marks.append(Mark(QRectF(face.x, face.y, face.width, face.height), color,
                          ": ".join(text for text in (name, problem) if text)))
    return marks
