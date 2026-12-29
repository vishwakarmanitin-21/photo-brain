"""Boxes over a photo that show which faces were found and what is wrong with them."""
from PySide6.QtCore import QRectF

from app.core.auto_shortlist import find_face_problem
from app.core.models import Photo
from app.ui.zoom_pan_view import Mark

_FINE, _PROBLEM, _PASSER_BY = "#2E7D32", "#C62828", "#8A8F98"


def face_marks(photo: Photo) -> list[Mark]:
    marks = []
    for face in photo.faces:
        if face.at != photo.still_at:
            continue        # seen elsewhere in the video
        problem = find_face_problem(face)
        color = _PROBLEM if problem else _FINE if face.main else _PASSER_BY
        marks.append(Mark(QRectF(face.x, face.y, face.width, face.height), color, problem or ""))
    return marks
