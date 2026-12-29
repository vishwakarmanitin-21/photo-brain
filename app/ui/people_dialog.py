"""Point out your family: everybody found in the folder, one tile each (FEAT-08).

Widgets only. Who looks like whom is app.core.family; storing it is the main window.
"""
from collections import defaultdict
from typing import Iterable

from PySide6.QtCore import QObject, QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from app.core.family import FolderPeople, Person
from app.core.models import Face, Photo
from app.ui import theme
from app.ui.image_loading import load_bounded_image
from app.ui.wrap_layout import WrapLayout

_BIG, _SMALL, _PAD = 104, 50, 8
_PHOTO_SIZE = 1600      # enough to cut a small face out of
_LOADERS = 6
_MOST_SUGGESTED = 6


def cut_out_face(image: QImage, face: Face, size: int) -> QImage:
    """A square picture of one face, with some hair and chin around it."""
    w, h = image.width(), image.height()
    side = max(face.width * w, face.height * h) * 1.5
    left = (face.x + face.width / 2) * w - side / 2
    top = (face.y + face.height / 2) * h - side / 2
    square = QRect(round(left), round(top), max(1, round(side)), max(1, round(side)))
    return image.copy(square).scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


class _Relay(QObject):
    ready = Signal(str, object, QImage)     # photo id, face, picture


class _CutOut(QRunnable):
    """Opens one photo once and cuts out every face wanted from it."""

    def __init__(self, photo: Photo, faces: list[Face], size: int, relay: _Relay):
        super().__init__()
        self._photo, self._faces, self._size, self._relay = photo, faces, size, relay

    def run(self):
        image = load_bounded_image(self._photo.filepath, _PHOTO_SIZE)
        if image.isNull():
            return
        try:
            for face in self._faces:
                self._relay.ready.emit(self._photo.id, face, cut_out_face(image, face, self._size))
        except RuntimeError:
            pass    # the dialog is gone


_TILE = QSize(_BIG + _SMALL + 4 + 2 * _PAD, _BIG + 2 * _PAD + 24)


class PersonTile(QAbstractButton):
    """One person: their clearest face, two more of theirs, and a tick."""

    def __init__(self, person: Person, parent=None):
        super().__init__(parent)
        self.person = person
        self.pictures: dict[tuple[str, Face], QImage] = {}
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(_TILE)
        count = len(person.photo_ids)
        self._caption = f"{count:,} photo{'' if count == 1 else 's'}"
        self.setAccessibleName(f"Person in {self._caption}")

    def add_picture(self, key: tuple[str, Face], picture: QImage) -> None:
        self.pictures[key] = picture
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        palette, card = self.palette(), self.rect().adjusted(2, 2, -2, -2)
        strong = self.isChecked() or self.hasFocus() or self.underMouse()
        color = QColor(theme.ACCENT) if strong else theme.hairline(palette)
        painter.setPen(QPen(color, 3 if self.isChecked() else 1.5))
        painter.setBrush(palette.color(QPalette.Base))
        painter.drawRoundedRect(card, 8, 8)

        places = [QRect(_PAD, _PAD, _BIG, _BIG),
                  QRect(_PAD + _BIG + 4, _PAD, _SMALL, _SMALL),
                  QRect(_PAD + _BIG + 4, _PAD + _BIG - _SMALL, _SMALL, _SMALL)]
        for place, key in zip(places, self.person.examples):
            picture = self.pictures.get(key)
            if picture is None:
                painter.fillRect(place, palette.color(QPalette.AlternateBase))
            else:
                painter.drawImage(place, picture)

        font = self.font()
        font.setPointSize(theme.SMALL_PT)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.Text))
        painter.drawText(QRect(_PAD, _PAD + _BIG + 2, self.width() - 2 * _PAD, 22),
                         Qt.AlignLeft | Qt.AlignVCenter, self._caption)
        if self.isChecked():
            spot = QRect(_PAD + 4, _PAD + 4, 24, 24)
            painter.setPen(QPen(Qt.white, 2))
            painter.setBrush(QColor(theme.ACCENT))
            painter.drawEllipse(spot)
            painter.setPen(QPen(Qt.white, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline([spot.topLeft() + QPoint(*p) for p in ((7, 12), (11, 16), (18, 8))])


class PeopleDialog(QDialog):
    """Ask which of the people in this folder are family. `chosen()` has the answer."""

    forget_requested = Signal()

    def __init__(self, people: FolderPeople, photos: Iterable[Photo], parent=None):
        super().__init__(parent)
        self._people = people
        self._photos = {p.id: p for p in photos}
        self._chosen: set[int] = people.family()
        self._tiles: dict[int, list[PersonTile]] = defaultdict(list)
        self._pictures: dict[tuple[str, Face], QImage] = {}
        self._asked: set[tuple[str, Face]] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)
        self._relay = _Relay()
        self._relay.ready.connect(self._on_picture)
        self.setWindowTitle("My family")
        self.resize(980, 720)
        self._build_ui()
        self._refresh()

    # ── building ──
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)
        title, hint = QLabel("Who is in your family?"), QLabel(
            "Click everyone whose photos you want to keep. PhotoBrain remembers them for your "
            "next folders. What it knows about faces never leaves this PC.")
        theme.style_text(title, theme.TITLE_PT, bold=True)
        theme.style_text(hint, soft=True)
        hint.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(hint)

        self._alike_box = QWidget()
        alike = QVBoxLayout(self._alike_box)
        alike.setContentsMargins(0, 4, 0, 4)
        self._alike_label = QLabel("Is this one of them too? The same person can look different from the side or in sunglasses.")
        theme.style_text(self._alike_label, bold=True)
        self._alike_label.setWordWrap(True)
        self._alike_row = QHBoxLayout()
        self._alike_row.setSpacing(10)
        self._alike_row.addStretch(1)
        alike.addWidget(self._alike_label)
        alike.addLayout(self._alike_row)

        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        often = [p for p in self._people.people if len(p.photo_ids) > 1]
        once = [p for p in self._people.people if len(p.photo_ids) == 1]
        # People recognised from before come first: they are what needs a glance.
        content.addLayout(self._wrapped(sorted(often, key=lambda p: not p.is_family)))
        self._once_box = QWidget()
        self._once_box.setLayout(self._wrapped(once))
        self._once_btn = QPushButton(f"Show people seen only once ({len(once):,})")
        theme.style_link(self._once_btn)
        self._once_btn.setVisible(bool(once))
        self._once_btn.clicked.connect(self._toggle_once)
        content.addWidget(self._once_btn, 0, Qt.AlignLeft)
        content.addWidget(self._once_box)
        content.addStretch(1)
        self._once_box.setVisible(False)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.NoFrame)
        self._scroll.setWidget(body)
        layout.addWidget(self._scroll, 1)
        # Below the others, so nothing moves under the mouse when it comes up.
        layout.addWidget(self._alike_box)
        self._load_pictures(often)
        self._once = once
        if any(p.is_family for p in once):
            self._toggle_once()

        bottom = QHBoxLayout()
        self._forget_btn = QPushButton("Forget everyone…")
        self._forget_btn.setToolTip("Erase everything PhotoBrain knows about faces from this PC")
        theme.style_link(self._forget_btn)
        self._forget_btn.clicked.connect(self._forget)
        self._summary = QLabel()
        theme.style_text(self._summary, soft=True)
        cancel = QPushButton("Cancel")
        theme.style_secondary(cancel)
        cancel.clicked.connect(self.reject)
        self._ok = QPushButton("Keep photos of them")
        theme.style_primary(self._ok)
        self._ok.setDefault(True)
        self._ok.clicked.connect(self.accept)
        bottom.addWidget(self._forget_btn)
        bottom.addWidget(self._summary, 1, Qt.AlignRight | Qt.AlignVCenter)
        bottom.addSpacing(8)
        bottom.addWidget(cancel)
        bottom.addWidget(self._ok)
        layout.addLayout(bottom)

    def _wrapped(self, people: list[Person]) -> WrapLayout:
        row = WrapLayout(10)
        for person in people:
            row.addWidget(self._tile(person))
        return row

    def _tile(self, person: Person) -> PersonTile:
        tile = PersonTile(person)
        tile.setChecked(person.number in self._chosen)
        for key in person.examples:
            if key in self._pictures:
                tile.pictures[key] = self._pictures[key]
        tile.clicked.connect(lambda _=False, n=person.number: self._toggle(n))
        self._tiles[person.number].append(tile)
        return tile

    # ── pictures ──
    def _load_pictures(self, people: Iterable[Person]) -> None:
        wanted: dict[str, list[Face]] = {}
        for person in people:
            for key in person.examples:
                if key not in self._asked and key[0] in self._photos:
                    self._asked.add(key)
                    wanted.setdefault(key[0], []).append(key[1])
        size = round(_BIG * max(1.0, self.devicePixelRatioF()))
        for photo_id, faces in wanted.items():
            self._pool.start(_CutOut(self._photos[photo_id], faces, size, self._relay))

    def _on_picture(self, photo_id: str, face: Face, picture: QImage) -> None:
        key = (photo_id, face)
        self._pictures[key] = picture
        for tiles in self._tiles.values():
            for tile in tiles:
                if key in tile.person.examples:
                    tile.add_picture(key, picture)

    def wait_for_pictures(self) -> None:
        self._pool.waitForDone(10000)

    def done(self, result: int) -> None:
        self._pool.clear()
        self._pool.waitForDone(5000)
        super().done(result)

    # ── choosing ──
    def chosen(self) -> set[int]:
        return set(self._chosen)

    def _toggle(self, number: int) -> None:
        self._chosen ^= {number}
        self._refresh()

    def _toggle_once(self) -> None:
        shown = self._once_box.isHidden()
        self._once_box.setVisible(shown)
        self._once_btn.setText(f"{'Hide' if shown else 'Show'} people seen only once ({len(self._once):,})")
        if shown:
            self._load_pictures(self._once)

    def _refresh(self) -> None:
        for number, tiles in self._tiles.items():
            for tile in tiles:
                tile.setChecked(number in self._chosen)
        self._show_look_alikes()
        photos = self._people.matches(self._chosen)
        sure = sum(match.sure for match in photos.values())
        self._ok.setEnabled(bool(self._chosen))
        self._summary.setText(
            f"In {sure:,} photos, perhaps {len(photos) - sure:,} more" if self._chosen else "Nobody chosen yet")

    def _show_look_alikes(self) -> None:
        while self._alike_row.count() > 1:
            tile = self._alike_row.takeAt(0).widget()
            self._tiles[tile.person.number].remove(tile)
            tile.hide()
            tile.deleteLater()      # it may be the one just clicked
        by_number = {p.number: p for p in self._people.people}
        # Somebody seen once is not worth a question: one photo at most hangs on it.
        people = [by_number[n] for n in self._people.look_alikes(self._chosen)
                  if len(by_number[n].photo_ids) > 1][:_MOST_SUGGESTED]
        room = max(1, (self.width() - 44) // (_TILE.width() + 10))
        for place, person in enumerate(people[:room]):
            self._alike_row.insertWidget(place, self._tile(person))
        self._load_pictures(people)
        self._alike_box.setVisible(bool(people))

    def _forget(self) -> None:
        answer = QMessageBox.question(
            self, "Forget Everyone?",
            "This erases everything PhotoBrain knows about faces: who your family is, and the face "
            "descriptions stored with your sorted folders.\n\nYour photos and their folders are not "
            "touched. You would have to point out your family again.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer == QMessageBox.Yes:
            self.forget_requested.emit()
            self.reject()
