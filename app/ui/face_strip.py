"""Everybody's face enlarged, shot under shot, the same person in the same column (FEAT-17).

To see at a glance who blinked, without zooming from face to face. The cut-outs are
only shown, never saved.
"""
from typing import Mapping, Optional, Sequence

from PySide6.QtCore import QObject, QRect, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QGridLayout, QLabel, QScrollArea, QWidget

from app.core.auto_shortlist import find_face_problem
from app.core.face_columns import face_columns
from app.core.models import Face, Photo, Verdict
from app.ui import theme
from app.ui.image_loading import load_full_image

_FACE_PX = 104
_AROUND = 0.45      # of a face's size, shown on each side of it


class _FaceTile(QWidget):
    """One face, and what is wrong with it."""

    clicked = Signal()

    def __init__(self, face: Optional[Face], who: str, parent=None):
        super().__init__(parent)
        self.face = face
        self._problem = find_face_problem(face) if face else "not seen here"
        self._picture = QPixmap()
        line = self.fontMetrics().height()
        self.setFixedSize(QSize(_FACE_PX, _FACE_PX + 2 * line + 4))
        words = f"{who or 'This person'}: {self._problem or 'looks fine'}"
        self.setAccessibleName(words)
        self.setToolTip(f"{words}. Click to see this face large in every shot." if face else words)
        if face:
            self.setCursor(Qt.PointingHandCursor)
            self.setFocusPolicy(Qt.TabFocus)

    def show_picture(self, cut: QImage) -> None:
        self._picture = QPixmap.fromImage(cut)
        self._picture.setDevicePixelRatio(self.devicePixelRatioF())
        self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self.face is not None and event.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        frame = QRect(0, 0, _FACE_PX, _FACE_PX)
        soft = theme.muted(self.palette())
        if not self._picture.isNull():
            size = self._picture.deviceIndependentSize().toSize()
            place = QRect(0, 0, size.width(), size.height())
            place.moveCenter(frame.center())
            painter.drawPixmap(place, self._picture)
        color = QColor(theme.verdict_ink(Verdict.DELETE if self._problem else Verdict.KEEP)) if self.face else theme.hairline(self.palette())
        painter.setPen(QPen(color, 3 if self.face else 1, Qt.SolidLine if self.face else Qt.DashLine))
        painter.drawRect(frame.adjusted(1, 1, -2, -2))
        if self.hasFocus():
            painter.setPen(QPen(self.palette().color(QPalette.WindowText), 2, Qt.DotLine))
            painter.drawRect(frame.adjusted(5, 5, -6, -6))
        if self._problem:
            painter.setPen(self.palette().color(QPalette.WindowText) if self.face else soft)
            below = QRect(0, _FACE_PX + 2, _FACE_PX, self.height() - _FACE_PX - 2)
            painter.drawText(below, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self._problem)


def around_face(face: Face, size: QSize) -> QRect:
    """The square of the picture around a face, kept inside it."""
    width, height = size.width(), size.height()
    side = max(face.width * width, face.height * height) * (1 + 2 * _AROUND)
    side = max(8, min(round(side), width, height))
    x = round((face.x + face.width / 2) * width - side / 2)
    y = round((face.y + face.height / 2) * height - side / 2)
    return QRect(max(0, min(x, width - side)), max(0, min(y, height - side)), side, side)


class _Cut(QObject):
    done = Signal(str, object)      # photo id, a picture for each face


class _CutTask(QRunnable):
    """Cuts the faces out of the whole photo, off the UI thread: a screen-sized one
    has too few pixels to tell whether somebody's eyes are open."""

    def __init__(self, photo: Photo, faces: list[Face], size_px: int, relay: _Cut):
        super().__init__()
        self.photo, self.faces, self.size_px, self.relay = photo, faces, size_px, relay

    def run(self):
        image = load_full_image(self.photo.filepath, self.photo.picture_at)
        cuts = [] if image.isNull() else [
            image.copy(around_face(face, image.size())).scaled(
                self.size_px, self.size_px, Qt.KeepAspectRatio, Qt.SmoothTransformation) for face in self.faces]
        try:
            self.relay.done.emit(self.photo.id, cuts)
        except RuntimeError:
            pass    # closed before this finished


class FaceStrip(QScrollArea):
    """A row for each photo and a column for each person; none (`people` is 0) if
    there are no faces to compare."""

    face_clicked = Signal(object)   # by photo id, the Face of the person clicked

    def __init__(self, photos: Sequence[Photo], names: Optional[Mapping[str, Mapping[Face, str]]] = None,
                 groups: Optional[Mapping[str, Mapping[Face, int]]] = None, parent=None):
        super().__init__(parent)
        columns = face_columns(photos, names or {}, groups)
        self.people = len(columns)
        self._tiles: dict[str, list[_FaceTile]] = {p.id: [] for p in photos}
        inside = QWidget()
        grid = QGridLayout(inside)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        named = any(column.name for column in columns)
        for number, column in enumerate(columns, start=1):
            if named:
                title = QLabel(column.name)
                title.setAlignment(Qt.AlignCenter)
                theme.style_text(title, theme.SMALL_PT, bold=True)
                grid.addWidget(title, 0, number)
            for row, photo in enumerate(photos, start=1):
                tile = _FaceTile(column.faces.get(photo.id), column.name)
                tile.clicked.connect(lambda faces=column.faces: self.face_clicked.emit(faces))
                self._tiles[photo.id].append(tile)
                grid.addWidget(tile, row, number)
        for row, photo in enumerate(photos, start=1):
            label = QLabel(photo.filename)
            label.setWordWrap(True)
            label.setFixedWidth(110)
            theme.style_text(label, theme.SMALL_PT, soft=True)
            grid.addWidget(label, row, 0)
        grid.setColumnStretch(len(columns) + 1, 1)
        self.setWidget(inside)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setAccessibleName("Everybody's face in each shot")
        self._wanted = inside.sizeHint().height() + self.horizontalScrollBar().sizeHint().height() + 2
        self._photos = list(photos)
        self._loaded = False
        self._relay = _Cut()
        self._relay.done.connect(self._on_cut)

    def wanted_height(self) -> int:
        """The height that shows every row."""
        return self._wanted if self.people else 0

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            size_px = round(_FACE_PX * self.devicePixelRatioF())
            for photo in self._photos:
                faces = [tile.face for tile in self._tiles[photo.id] if tile.face]
                if faces:
                    QThreadPool.globalInstance().start(_CutTask(photo, faces, size_px, self._relay))

    def _on_cut(self, photo_id: str, cuts: list[QImage]) -> None:
        for tile, cut in zip((t for t in self._tiles[photo_id] if t.face), cuts):
            tile.show_picture(cut)
