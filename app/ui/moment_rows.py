"""Similar shots side by side, to see at a glance whether the right one is kept (UX-32).

One card per moment: the kept shot has a green frame, and a click on another picture
keeps that one instead. Under a picture stand the faces cut out large, everybody in
the same place in every shot, because closed eyes are too small to see in the picture.
A face is marked only where another shot shows that person better.

Only the cards near the screen exist and only their pictures are loaded, so a folder of
any size opens as fast as a small one. It shows and reports; the owner decides.
"""
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QObject, QRect, QRectF, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from app.core.auto_shortlist import find_face_problem
from app.core.face_columns import face_columns
from app.core.models import Face, Photo, Verdict
from app.core.moments import Moment
from app.ui import theme
from app.ui.face_strip import around_face
from app.ui.image_loading import load_bounded_image, upright_size
from app.ui.photo_grid import ThumbLoader
from app.util.cloud_files import download_size

_WIDE, _TALL = 230, 300 # height of a picture, by its shape, in a window of _USUAL_WIDTH
_USUAL_WIDTH = 1450
_SURE = 0.80            # of that size where the app is sure: those are only skimmed
_NARROWEST = 150        # room for the reason under a picture
_NO_ROOM = 215          # narrower than this, the reason goes below the button
_USUAL_SHAPE = 4 / 3
_AHEAD = 6              # how many cards further on one may be taken from to fill a line
_MEASURING = 0.4        # seconds spent on finding the shapes of pictures, at most
_GAP = 8                # between shots
_PAD = 10               # inside a card
_BETWEEN = 12           # between cards
_FACE = 58
_FACE_GAP = 4
_BIG_FACE = 76          # a face shown this large in the picture needs no cut-out
_LOOK_PX = 2400         # enough of the photo for its faces to be cut out sharply
_SPARE = 500            # pixels above and below the screen for which cards are built
_LOADERS = 6
_KEPT = 160             # pictures held ready, about 100 MB


@dataclass
class _Close:
    """A shot in the size it is shown, and its faces."""
    picture: QPixmap
    faces: list[QPixmap]


class _Relay(QObject):
    done = Signal(str, QImage, list)


class _CloseTask(QRunnable):
    def __init__(self, photo: Photo, faces: list[Face], shot_px: QSize, face_px: int, loader: "CloseLoader"):
        super().__init__()
        self.photo, self.faces, self.shot_px, self.face_px, self.loader = photo, faces, shot_px, face_px, loader

    def run(self):
        picture, cuts = QImage(), []
        # Scrolled past by now, or a file Windows would have to download first.
        if self.photo.id in self.loader.wanted and download_size(self.photo.filepath) is None:
            image = load_bounded_image(self.photo.filepath, _LOOK_PX if self.faces else max(self.shot_px.width(), self.shot_px.height()), self.photo.picture_at)
            if not image.isNull():
                picture = image.scaled(self.shot_px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                cuts = [image.copy(around_face(face, image.size())).scaled(
                    self.face_px, self.face_px, Qt.KeepAspectRatio, Qt.SmoothTransformation) for face in self.faces]
        try:
            self.loader.relay.done.emit(self.photo.id, picture, cuts)
        except RuntimeError:
            pass    # the screen is gone


class CloseLoader(QObject):
    """Loads shots from the photos themselves, those on screen first."""

    ready = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.wanted: frozenset[str] = frozenset()       # on screen now; read by the loading threads
        self.relay = _Relay()
        self.relay.done.connect(self._on_done)
        self._ready: OrderedDict[str, _Close] = OrderedDict()
        self._waiting: set[str] = set()
        self._order = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)

    def get(self, photo: Photo) -> Optional[_Close]:
        close = self._ready.get(photo.id)
        if close is not None:
            self._ready.move_to_end(photo.id)
        return close

    def ask(self, photo: Photo, faces: list[Face], shot_px: QSize, face_px: int) -> None:
        if photo.id in self._ready or photo.id in self._waiting:
            return
        self._waiting.add(photo.id)
        self._order += 1
        self._pool.start(_CloseTask(photo, faces, shot_px, face_px, self), self._order)

    def clear(self) -> None:
        self._pool.clear()
        self._waiting.clear()
        self._ready.clear()

    def wait(self) -> None:
        self._pool.waitForDone(20000)

    def _on_done(self, photo_id: str, picture: QImage, cuts: list[QImage]) -> None:
        self._waiting.discard(photo_id)
        if picture.isNull():
            return      # the small picture stays
        self._ready[photo_id] = _Close(QPixmap.fromImage(picture), [QPixmap.fromImage(cut) for cut in cuts])
        while len(self._ready) > _KEPT:
            self._ready.popitem(last=False)
        self.ready.emit(photo_id)


def _when(photo: Photo) -> str:
    try:
        return datetime.fromisoformat(photo.exif_datetime).strftime("%d %b, %H:%M").lstrip("0")
    except (TypeError, ValueError):
        return ""


def _worse_faces(photos: Sequence[Photo], faces: Mapping[str, list[Optional[Face]]]) -> set[Face]:
    """The faces with a problem which the same person does not have in another shot.
    A problem that all shots share is no help in choosing one."""
    worse: set[Face] = set()
    for column in zip(*(faces[p.id] for p in photos)):
        seen = [face for face in column if face is not None]
        bad = [face for face in seen if find_face_problem(face)]
        if len(bad) < len(seen):
            worse.update(bad)
    return worse


class _Picture(QAbstractButton):
    """One shot and its faces. A click keeps it instead of the others."""

    def __init__(self, photo: Photo, box: QSize, faces: list[Optional[Face]], worse: set[Face], parent=None):
        super().__init__(parent)
        self.photo, self.faces, self._box, self._worse = photo, faces, box, worse
        self._small: Optional[QPixmap] = None
        self._close: Optional[_Close] = None
        self.current = False
        self.setFixedSize(box.width(), box.height() + (_FACE + _FACE_GAP if faces else 0))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)     # the list has the focus and moves the mark

    def show_small(self, picture: Optional[QPixmap]) -> None:
        self._small = picture
        self.update()

    def show_close(self, close: Optional[_Close]) -> None:
        self._close = close
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        palette, kept = self.palette(), self.photo.verdict == Verdict.KEEP
        frame = QRect(0, 0, self._box.width(), self._box.height())
        inside = frame.adjusted(5, 5, -5, -5)
        picture = self._close.picture if self._close else self._small
        if picture is not None and not picture.isNull():
            size = picture.size().scaled(inside.size(), Qt.KeepAspectRatio)
            place = QRect(0, 0, size.width(), size.height())
            place.moveCenter(inside.center())
            painter.drawPixmap(place, picture)
        else:
            painter.setPen(theme.muted(palette))
            painter.drawText(inside, Qt.AlignCenter, "Loading…" if picture is None else "Can't be shown")

        if kept:
            pen = QPen(QColor(theme.verdict_ink(Verdict.KEEP)), 4)
        elif self.underMouse():
            pen = QPen(QColor(theme.accent()), 2)
        else:
            pen = QPen(theme.hairline(palette), 1)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(frame).adjusted(2, 2, -2, -2), 7, 7)
        if self.current:
            painter.setPen(QPen(palette.color(QPalette.WindowText), 2, Qt.DotLine))
            painter.drawRoundedRect(QRectF(frame).adjusted(6, 6, -6, -6), 5, 5)
        self._paint_faces(painter)

    def _paint_faces(self, painter: QPainter) -> None:
        cuts = iter(self._close.faces if self._close else ())
        for place, face in enumerate(self.faces):
            box = QRect(place * (_FACE + _FACE_GAP), self._box.height() + _FACE_GAP, _FACE, _FACE)
            if face is None:
                painter.setPen(QPen(theme.hairline(self.palette()), 1, Qt.DashLine))
                painter.drawRect(box.adjusted(0, 0, -1, -1))
                continue
            cut = next(cuts, None)
            if cut is not None:
                painter.drawPixmap(box, cut)
            problem = face in self._worse
            painter.setPen(QPen(QColor(theme.verdict_ink(Verdict.DELETE)) if problem else theme.hairline(self.palette()),
                                3 if problem else 1))
            painter.drawRect(box.adjusted(1, 1, -2, -2) if problem else box.adjusted(0, 0, -1, -1))


class _Shot(QWidget):
    """A picture, the button that shows and changes its side, and the reason."""

    def __init__(self, picture: _Picture, parent=None):
        super().__init__(parent)
        self.picture = picture
        self.verdict_btn = QPushButton()
        self.verdict_btn.setFocusPolicy(Qt.NoFocus)
        self.verdict_btn.setCursor(Qt.PointingHandCursor)
        self.reason = QLabel()
        self.reason.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        theme.style_text(self.reason, theme.SMALL_PT)
        narrow = picture.width() < _NO_ROOM
        below = QVBoxLayout() if narrow else QHBoxLayout()
        below.setSpacing(3 if narrow else 7)
        below.addWidget(self.verdict_btn, 0, Qt.AlignLeft if narrow else Qt.Alignment())
        below.addWidget(self.reason, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(picture)
        layout.addLayout(below)
        layout.addStretch(1)
        self.setFixedWidth(picture.width())

    def show_decision(self, reason: str, who: str) -> None:
        photo = self.picture.photo
        kept = photo.verdict == Verdict.KEEP
        label = theme.VERDICT_LABEL[photo.verdict]
        self.verdict_btn.setText(label)
        theme.style_verdict(self.verdict_btn, photo.verdict)
        change = "Set this one aside" if kept else "Keep this one too"
        self.verdict_btn.setToolTip(change)
        self.verdict_btn.setAccessibleName(f"{label}: {photo.filename}. {change}")
        self.reason.setText(reason)
        self.reason.setToolTip(reason)
        details = f"{photo.filename}\n{reason}{who}"
        self.picture.setToolTip(details if kept else f"Click to keep this one instead\n{details}")
        self.picture.setAccessibleName(f"{photo.filename}, {label}, {reason}")
        self.picture.setAccessibleDescription("Keeps only this shot of the moment")
        self.picture.update()


class MomentCard(QFrame):
    """The shots of one moment that fit, the suggested one always among them."""

    def __init__(self, rows: "MomentRows", moment: Moment, places: int, box: QSize):
        super().__init__(rows.viewport())
        self.moment, self._rows, self._places, self.box = moment, rows, places, box
        self._page = 0
        self.shots: list[_Shot] = []
        self.setObjectName("card")
        self._when = QLabel()
        theme.style_text(self._when, theme.SMALL_PT, soft=True)
        self._mark = QLabel("Please check")
        theme.style_mark(self._mark)
        self._more = self._link("", "Show the other shots of this moment", self._turn_page)
        self._compare = self._link("Compare large", "See these shots side by side, large (C)",
                                   lambda: rows.compare_requested.emit([s.picture.photo.id for s in self.shots]))
        self._all = self._link("", "", lambda: rows.keep_all_requested.emit(self.moment.id))
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(self._when)
        head.addWidget(self._mark)
        head.addStretch(1)
        for button in (self._more, self._compare, self._all):
            head.addWidget(button)
        self._row = QHBoxLayout()
        self._row.setSpacing(_GAP)
        self._row.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(_PAD, 4, _PAD, 6)
        layout.setSpacing(4)
        layout.addLayout(head)
        layout.addLayout(self._row)
        layout.addStretch(1)
        self._more.setVisible(len(moment.shots) > places)
        self._fill()

    def _link(self, text: str, tip: str, on_click: Callable) -> QPushButton:
        button = QPushButton(text)
        theme.style_small_link(button)
        button.setToolTip(tip)
        button.setCursor(Qt.PointingHandCursor)
        button.setFocusPolicy(Qt.NoFocus)
        button.clicked.connect(on_click)
        return button

    def _shown(self) -> list[Photo]:
        """The suggested shot, and the rivals whose turn it is."""
        shots, others = self.moment.shots, self._places - 1
        start = 1 + self._page * others
        return [shots[0], *shots[start:start + others]]

    def _turn_page(self) -> None:
        pages = -(-(len(self.moment.shots) - 1) // (self._places - 1))
        self._page = (self._page + 1) % pages
        self._fill()
        self._rows.card_changed(self)

    def show_shot(self, photo_id: str) -> None:
        """Turn to the page this shot is on."""
        place = next(i for i, p in enumerate(self.moment.shots) if p.id == photo_id)
        page = max(0, place - 1) // (self._places - 1)
        if page != self._page:
            self._page = page
            self._fill()
            self._rows.card_changed(self)

    def _fill(self) -> None:
        for shot in self.shots:
            self._row.removeWidget(shot)
            shot.setParent(None)
            shot.deleteLater()
        photos = self._shown()
        faces = self._rows.faces_of(photos, self.box)
        worse = _worse_faces(photos, faces)
        self.shots = []
        for photo in photos:
            shot = _Shot(_Picture(photo, self.box, faces[photo.id], worse))
            shot.picture.clicked.connect(lambda _=False, i=photo.id: self._rows.pick(self.moment.id, i))
            shot.verdict_btn.clicked.connect(lambda _=False, i=photo.id: self._rows.toggle_requested.emit([i]))
            self.shots.append(shot)
            self._row.insertWidget(len(self.shots) - 1, shot, 0, Qt.AlignTop)
        self.refresh()

    def refresh(self) -> None:
        photos = self.moment.shots
        when = _when(photos[0])
        shown = f"{len(self.shots)} of {len(photos)}" if len(self.shots) < len(photos) else str(len(photos))
        self._when.setText(f"{when}  ·  {shown} shots" if when else f"{shown} shots")
        left = len(photos) - 1 - (self._page + 1) * (self._places - 1)
        self._more.setText(f"Show {min(left, self._places - 1)} more" if left > 0 else "Back to the first")
        unsure = self._rows.is_unsure(self.moment)
        self._mark.setVisible(unsure)
        everything = all(p.verdict == Verdict.KEEP for p in photos)
        self._all.setText("Keep only the best" if everything else "Keep all")
        self._all.setToolTip("Back to keeping one shot" if everything else f"Keep all {len(photos)} shots of this moment")
        for shot in self.shots:
            shot.show_decision(self._rows.reason_of(shot.picture.photo), self._rows.who_of(shot.picture.photo))
        line = theme.hairline(self.palette()).name()
        edge = theme.mark_edge() if unsure else line
        self.setStyleSheet(f"#card {{ background: palette(base); border: 1px solid {edge}; border-radius: 10px; }}")


@dataclass
class _Line:
    """Cards beside each other, or a heading above them."""
    top: int
    height: int
    cards: list[tuple[int, Moment]] = field(default_factory=list)   # x, moment
    heading: str = ""


class MomentRows(QAbstractScrollArea):
    keep_only_requested = Signal(str, str)      # moment id, photo id: this shot, not the others
    keep_all_requested = Signal(str)            # moment id
    toggle_requested = Signal(list)             # photo ids
    verdict_requested = Signal(list, object)    # photo ids, Verdict
    open_requested = Signal(str)                # photo id, to see it large
    compare_requested = Signal(list)            # photo ids
    selection_changed = Signal()

    def __init__(self, reason_of: Callable[[Photo], str], is_unsure: Callable[[Moment], bool], parent=None):
        super().__init__(parent)
        self.reason_of, self.is_unsure = reason_of, is_unsure
        self.cards: dict[str, MomentCard] = {}      # only those near the screen
        self._moments: list[Moment] = []
        self._place_of: dict[str, tuple[Moment, int]] = {}      # by photo id
        self._first_sure = 0        # how many moments come first because they are unsure
        self._lines: list[_Line] = []
        self._order: list[Moment] = []      # as they stand on the screen
        self._line_of: dict[str, _Line] = {}
        self._shape: dict[str, float] = {}      # of each moment's pictures: width by height
        self._sizes: dict[str, tuple[QSize, int]] = {}      # of its pictures, and how many fit
        self._scale = 0.0
        self._current = ""
        self._names: Mapping[str, Mapping[Face, str]] = {}
        self._groups: Mapping[str, Mapping[Face, int]] = {}
        self._thumbs = ThumbLoader(self)
        self._thumbs.ready.connect(self._on_thumb)
        self._close = CloseLoader(self)
        self._close.ready.connect(self._on_close)
        self._headings: dict[int, QLabel] = {}
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setBackgroundRole(QPalette.Window)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.verticalScrollBar().setSingleStep(60)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Similar shots")

    # ── content ──
    def know_people(self, names: Mapping[str, Mapping[Face, str]], groups: Mapping[str, Mapping[Face, int]]) -> None:
        """Whose faces are whose, so that everybody stands in the same place in every shot."""
        self._names, self._groups = names, groups

    def set_moments(self, moments: Sequence[Moment]) -> None:
        """Show these, the unsure ones first. They stay in place until the next time."""
        unsure = [m for m in moments if self.is_unsure(m)]
        ids = {m.id for m in unsure}
        self._first_sure = len(unsure)
        self._moments = unsure + [m for m in moments if m.id not in ids]
        self._place_of = {p.id: (m, i) for m in self._moments for i, p in enumerate(m.shots)}
        self._measure()
        self._current = ""
        self._drop(list(self.cards))
        self.verticalScrollBar().setValue(0)
        self._arrange()
        self.selection_changed.emit()

    def photos(self) -> list[Photo]:
        return [p for m in self._order for p in m.shots]

    def shots_beside(self, photo_id: str) -> list[Photo]:
        """All shots of the moment this one belongs to."""
        found = self._place_of.get(photo_id)
        return list(found[0].shots) if found else []

    def selected_ids(self) -> list[str]:
        return [self._current] if self._current else []

    def select(self, photo_id: str) -> None:
        if photo_id not in self._place_of:
            return
        self._current = photo_id
        moment = self._place_of[photo_id][0]
        self._ensure_visible(moment)
        self.cards[moment.id].show_shot(photo_id)
        self._mark_current()
        self.selection_changed.emit()

    def refresh(self, photo_id: str) -> None:
        moment = self._place_of.get(photo_id)
        card = self.cards.get(moment[0].id) if moment else None
        if card is not None:
            card.refresh()

    def picture_changed(self, photo_id: str) -> None:
        self._thumbs.forget(photo_id)
        shot = self._shot(photo_id)
        if shot is not None:
            shot.picture.show_small(self._thumbs.get(shot.picture.photo))

    def forget_pictures(self) -> None:
        self._thumbs.clear()
        self._close.clear()

    def wait_for_pictures(self) -> None:
        self._thumbs.wait()
        self._close.wait()

    def who_of(self, photo: Photo) -> str:
        """What is wrong with whose face, for the tooltip."""
        names = self._names.get(photo.id, {})
        found = [f"{names.get(face, 'Somebody')}: {problem}" for face in photo.faces if (problem := find_face_problem(face))]
        return "".join(f"\n{text}" for text in found)

    def faces_of(self, photos: Sequence[Photo], box: QSize) -> dict[str, list[Optional[Face]]]:
        """By photo, the faces to cut out: the same people in the same order."""
        nothing: dict[str, list[Optional[Face]]] = {p.id: [] for p in photos}
        columns = face_columns(photos, self._names, self._groups)
        # What nobody's eyes were found in is often no face at all, but a hand.
        columns = [c for c in columns if c.name or any(face.eyes_open is not None for face in c.faces.values())]
        everybody = [face for column in columns for face in column.faces.values()]
        if not everybody or min(_shown_size(face, box) for face in everybody) >= _BIG_FACE:
            return nothing
        room = (box.width() + _FACE_GAP) // (_FACE + _FACE_GAP)
        if len(columns) > room:
            # Those who differ from shot to shot say most, then those known by name.
            def importance(column) -> tuple:
                problems = {find_face_problem(face) for face in column.faces.values()}
                return (-len(problems) if len(column.faces) == len(photos) else 0, not column.name,
                        -max(face.width * face.height for face in column.faces.values()))
            best = sorted(columns, key=importance)[:room]
            columns = [column for column in columns if any(column is b for b in best)]
        return {p.id: [column.faces.get(p.id) for column in columns] for p in photos}

    # ── what the user does ──
    def pick(self, moment_id: str, photo_id: str) -> None:
        self._current = photo_id
        self._mark_current()
        self.setFocus()
        self.keep_only_requested.emit(moment_id, photo_id)
        self.selection_changed.emit()

    def keyPressEvent(self, event) -> None:
        key, moments = event.key(), self._order
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier) or not moments:
            super().keyPressEvent(event)
            return
        if not self._current:
            if key in (Qt.Key_Down, Qt.Key_Right, Qt.Key_Up, Qt.Key_Left):
                self.select(self._first_on_screen().shots[0].id)
            else:
                super().keyPressEvent(event)
            return
        moment, place = self._place_of[self._current]
        if key in (Qt.Key_Left, Qt.Key_Right):
            step = place + (1 if key == Qt.Key_Right else -1)
            if 0 <= step < len(moment.shots):
                self.select(moment.shots[step].id)
        elif key in (Qt.Key_Down, Qt.Key_Up):
            step = moments.index(moment) + (1 if key == Qt.Key_Down else -1)
            if 0 <= step < len(moments):
                self.select(moments[step].shots[0].id)
        elif key == Qt.Key_Space:
            self.pick(moment.id, self._current)
        elif Qt.Key_1 <= key <= Qt.Key_9 and key - Qt.Key_1 < len(self.cards[moment.id].shots):
            self.pick(moment.id, self.cards[moment.id].shots[key - Qt.Key_1].picture.photo.id)
        elif key in (Qt.Key_K, Qt.Key_A):
            self.verdict_requested.emit([self._current], Verdict.KEEP if key == Qt.Key_K else Verdict.ARCHIVE)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.open_requested.emit(self._current)
        elif key == Qt.Key_C:
            self.compare_requested.emit([s.picture.photo.id for s in self.cards[moment.id].shots])
        else:
            super().keyPressEvent(event)

    def _first_on_screen(self) -> Moment:
        top = self.verticalScrollBar().value()
        return next((line.cards[0][1] for line in self._lines if line.cards and line.top + line.height // 2 >= top),
                    self._order[0])

    # ── laying out ──
    def _measure(self) -> None:
        """The shape of each moment's pictures, so that no room is wasted around them."""
        end = time.monotonic() + _MEASURING
        self._shape = {}
        for moment in self._moments:
            shapes = []
            for photo in moment.shots[:3]:
                if time.monotonic() > end:
                    break
                size = QImageReader(photo.thumb_path).size() if photo.thumb_path else upright_size(photo.filepath)
                if size.isValid() and size.height() > 0:
                    shapes.append(size.width() / size.height())
            self._shape[moment.id] = max(0.5, min(2.0, median(shapes) if shapes else _USUAL_SHAPE))

    def _fit(self) -> None:
        room = self.viewport().width() - 2
        self._scale = max(0.85, min(1.4, room / _USUAL_WIDTH))
        self._sizes = {}
        for number, moment in enumerate(self._moments):
            shape = self._shape[moment.id]
            height = (_WIDE if shape > 1.1 else _TALL) * self._scale * (1.0 if number < self._first_sure else _SURE)
            width = min(max(_NARROWEST, height * shape), (room - 2 * _PAD - 2 - _GAP) / 2)
            box = QSize(round(width), round(min(height, width / shape + 10)) if width < height * shape else round(height))
            self._sizes[moment.id] = box, max(2, (room - 2 * _PAD - 2 + _GAP) // (box.width() + _GAP))

    def _card_size(self, moment: Moment) -> QSize:
        """With the height of everything in it."""
        box, places = self._sizes[moment.id]
        line = self.fontMetrics().height()
        caption = line + 12 + (line + 4 if box.width() < _NO_ROOM else 0)
        return QSize(min(len(moment.shots), places) * (box.width() + _GAP) - _GAP + 2 * _PAD + 2,
                     4 + (line + 10) + 4 + box.height() + (_FACE + _FACE_GAP if self._has_faces(moment) else 0) + 6 + caption + 8)

    def _arrange(self) -> None:
        self._fit()
        room = self.viewport().width() - 2
        text = self.fontMetrics().height()
        self._lines, top = [], 0
        parts = [(self._moments[:self._first_sure], _FIRST_HEADING), (self._moments[self._first_sure:], _SURE_HEADING)]
        for moments, heading in parts:
            if not moments:
                continue
            if self._first_sure:
                count = len(moments)
                self._lines.append(_Line(top, text + 16, heading=heading.format(
                    count=f"{count:,}", them="this moment" if count == 1 else f"these {count:,} moments")))
                top += text + 16 + 4
            line = None
            x = 0
            waiting = [(moment, self._card_size(moment)) for moment in moments]
            while waiting:
                fits = next((i for i, (_, size) in enumerate(waiting[:_AHEAD]) if x + size.width() <= room), 0)
                moment, size = waiting.pop(fits)
                if line is None or x + size.width() > room:
                    if line is not None:
                        top += line.height + _BETWEEN
                    line, x = _Line(top, 0), 0
                    self._lines.append(line)
                line.cards.append((x, moment))
                line.height = max(line.height, size.height())
                x += size.width() + _BETWEEN
            top += line.height + _BETWEEN
        self._line_of = {moment.id: line for line in self._lines for _, moment in line.cards}
        self._order = [moment for line in self._lines for _, moment in line.cards]
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        bar.setRange(0, max(0, top - self.viewport().height()))
        self._draw()

    def _has_faces(self, moment: Moment) -> bool:
        """Whether faces may be cut out here; faces_of decides for the shots that are shown."""
        faces = [(p.id, face) for p in moment.shots for face in p.faces]
        return (any(face.main or face in self._names.get(i, {}) for i, face in faces)
                and any(_shown_size(face, self._sizes[moment.id][0]) < _BIG_FACE for _, face in faces))

    def _draw(self) -> None:
        top, height = self.verticalScrollBar().value(), self.viewport().height()
        near = [line for line in self._lines
                if line.top + line.height > top - _SPARE and line.top < top + height + _SPARE]
        wanted = {moment.id for line in near for _, moment in line.cards}
        self._drop([i for i in self.cards if i not in wanted])
        for label in self._headings.values():
            label.hide()
        for line in near:
            if line.heading:
                self._heading(line, line.top - top)
            for x, moment in line.cards:
                card = self.cards.get(moment.id)
                new = card is None
                if new:
                    card = self.cards[moment.id] = MomentCard(self, moment, *reversed(self._sizes[moment.id]))
                    card.setFixedSize(self._card_size(moment))
                card.move(x, line.top - top)
                if new:
                    card.show()
        self._load_pictures()
        self._mark_current()

    def _heading(self, line: _Line, y: int) -> None:
        label = self._headings.get(line.top)
        if label is None:
            label = self._headings[line.top] = QLabel(self.viewport())
        theme.style_text(label, bold=True)
        label.setText(line.heading)
        label.setGeometry(2, y, self.viewport().width() - 4, line.height)
        label.show()

    def _load_pictures(self) -> None:
        ratio = self.devicePixelRatioF()
        seen = QRect(0, -150, self.viewport().width(), self.viewport().height() + 300)
        close = [card for card in self.cards.values() if card.geometry().intersects(seen)]
        self._close.wanted = frozenset(s.picture.photo.id for card in close for s in card.shots)
        for card in self.cards.values():
            for shot in card.shots:
                shot.picture.show_small(self._thumbs.get(shot.picture.photo))
        # What was asked for last comes first: ask from the bottom up.
        for card in sorted(close, key=lambda c: (-c.y(), -c.x())):
            for shot in reversed(card.shots):
                photo = shot.picture.photo
                ready = self._close.get(photo)
                shot.picture.show_close(ready)
                if ready is None:
                    self._close.ask(photo, [face for face in shot.picture.faces if face],
                                    (card.box - QSize(10, 10)) * ratio, round(_FACE * ratio))

    def card_changed(self, card: MomentCard) -> None:
        """Other shots are in it now."""
        self._load_pictures()
        self._mark_current()

    def _drop(self, ids: list[str]) -> None:
        for moment_id in ids:
            card = self.cards.pop(moment_id)
            card.setParent(None)
            card.deleteLater()

    def _shot(self, photo_id: str) -> Optional[_Shot]:
        moment = self._place_of.get(photo_id)
        card = self.cards.get(moment[0].id) if moment else None
        return next((s for s in card.shots if s.picture.photo.id == photo_id), None) if card else None

    def _on_thumb(self, photo_id: str) -> None:
        shot = self._shot(photo_id)
        if shot is not None:
            shot.picture.show_small(self._thumbs.get(shot.picture.photo))

    def _on_close(self, photo_id: str) -> None:
        shot = self._shot(photo_id)
        if shot is not None:
            shot.picture.show_close(self._close.get(shot.picture.photo))

    def _mark_current(self) -> None:
        for card in self.cards.values():
            for shot in card.shots:
                current = shot.picture.photo.id == self._current
                if current != shot.picture.current:
                    shot.picture.current = current
                    shot.picture.update()

    def _ensure_visible(self, moment: Moment) -> None:
        line, bar = self._line_of[moment.id], self.verticalScrollBar()
        if line.top < bar.value() or line.height > self.viewport().height():
            bar.setValue(line.top)
        elif line.top + line.height > bar.value() + self.viewport().height():
            bar.setValue(line.top + line.height - self.viewport().height())
        if moment.id not in self.cards:
            self._draw()

    def resizeEvent(self, event) -> None:
        bar = self.verticalScrollBar()
        place = self._first_on_screen() if self._moments and self._lines else None
        self._headings_away()
        self._drop(list(self.cards))
        scale = self._scale
        self._fit()
        if self._scale != scale:
            self._close.clear()     # the pictures were made for the other size
        self._arrange()
        if place is not None and bar.value() > 0:
            bar.setValue(self._line_of[place.id].top)

    def _headings_away(self) -> None:
        for label in self._headings.values():
            label.setParent(None)
            label.deleteLater()
        self._headings = {}

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self._draw()


def _shown_size(face: Face, box: QSize) -> float:
    return max(face.width * box.width(), face.height * box.height())


_FIRST_HEADING = "Please look at {them} first"
_SURE_HEADING = "PhotoBrain is sure about the other {count}. Skim them if you like"
