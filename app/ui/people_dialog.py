"""Point out your family: everybody found in the folder, one tile each (FEAT-08), and a
question about whoever is seen most: "Who is this?" (FEAT-09).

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
from app.core.known_people import same_name
from app.core.models import Face, Photo
from app.ui import theme
from app.ui.dialogs import ask
from app.ui.image_loading import load_bounded_image
from app.ui.name_card import NameCard
from app.ui.wrap_layout import WrapLayout

_BIG, _SMALL, _PAD = 104, 50, 8
_PHOTO_SIZE = 1600      # enough to cut a small face out of
_LOADERS = 6
_MOST_SUGGESTED = 6
_MOST_ASKED = 12        # people asked about by themselves; the rest wait to be clicked
_ASKED_FIRST = 6        # of these, before anybody who only looks like family
_WORTH_ASKING = 3       # photos somebody must be in for that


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
        for at in dict.fromkeys(face.at for face in self._faces):
            image = load_bounded_image(self._photo.filepath, _PHOTO_SIZE, at if self._photo.is_video else None)
            if image.isNull():
                continue
            try:
                for face in self._faces:
                    if face.at == at:
                        self._relay.ready.emit(self._photo.id, face, cut_out_face(image, face, self._size))
            except RuntimeError:
                return      # the dialog is gone


_TILE = QSize(_BIG + _SMALL + 4 + 2 * _PAD, _BIG + 2 * _PAD + 44)


class PersonTile(QAbstractButton):
    """One person: their clearest face, two more of theirs, their name, and a tick."""

    rename_requested = Signal(int)

    def __init__(self, person: Person, parent=None):
        super().__init__(parent)
        self.person = person
        self.pictures: dict[tuple[str, Face], QImage] = {}
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(_TILE)
        count = len(person.photo_ids)
        self._caption = f"{count:,} photo{'' if count == 1 else 's'}"
        self._name = ""
        self._rename_btn = QPushButton("Rename", self)
        theme.style_link(self._rename_btn)
        self._rename_btn.setCursor(Qt.PointingHandCursor)
        self._rename_btn.setAutoDefault(False)
        self._rename_btn.adjustSize()
        self._rename_btn.move(_TILE.width() - self._rename_btn.width() - 4, _TILE.height() - self._rename_btn.height() - 3)
        self._rename_btn.clicked.connect(lambda: self.rename_requested.emit(self.person.number))
        self.set_name("")

    def set_name(self, name: str) -> None:
        self._name = name
        self._rename_btn.setVisible(bool(name))
        self._rename_btn.setAccessibleName(f"Rename {name}")
        self.setAccessibleName(f"{name or 'Person'} in {self._caption}")
        self.update()

    def add_picture(self, key: tuple[str, Face], picture: QImage) -> None:
        self.pictures[key] = picture
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        palette, card = self.palette(), self.rect().adjusted(2, 2, -2, -2)
        strong = self.isChecked() or self.hasFocus() or self.underMouse()
        color = QColor(theme.accent()) if strong else theme.hairline(palette)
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

        lines = [(self._name, theme.BODY_PT, True)] if self._name else []
        for n, (text, size, bold) in enumerate([*lines, (self._caption, theme.SMALL_PT, False)]):
            font = self.font()
            font.setPointSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(palette.color(QPalette.Text))
            place = QRect(_PAD, _PAD + _BIG + (3 if lines else 12) + 20 * n, self.width() - 2 * _PAD, 20)
            painter.drawText(place, Qt.AlignLeft | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(text, Qt.ElideRight, place.width()))
        if self.isChecked():
            spot = QRect(_PAD + 4, _PAD + 4, 24, 24)
            tick = QColor(theme.on_accent())
            painter.setPen(QPen(tick, 2))
            painter.setBrush(QColor(theme.accent()))
            painter.drawEllipse(spot)
            painter.setPen(QPen(tick, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline([spot.topLeft() + QPoint(*p) for p in ((7, 12), (11, 16), (18, 8))])


class PeopleDialog(QDialog):
    """Ask who of the people in this folder is family, and what to call them.

    The answer is in `chosen()`, `names()`, `renamed()` and `strangers()`.
    """

    forget_requested = Signal()

    def __init__(self, people: FolderPeople, photos: Iterable[Photo], parent=None):
        super().__init__(parent)
        self._people = people
        self._photos = {p.id: p for p in photos}
        self._chosen: set[int] = people.family()
        self._by_number = {p.number: p for p in people.people}
        self._names: dict[int, str] = {p.number: p.name for p in people.people if p.is_family and p.name}
        self._renamed: dict[str, str] = {}
        self._strangers: set[int] = {p.number for p in people.people if p.is_stranger}
        self._skipped: set[int] = set()
        self._alike: list[int] = []             # people who look like somebody chosen
        self._asking: int | None = None         # clicked, so asked about before anybody else
        self._tiles: dict[int, list[PersonTile]] = defaultdict(list)
        self._pictures: dict[tuple[str, Face], QImage] = {}
        self._asked: set[tuple[str, Face]] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)
        self._relay = _Relay()
        self._relay.ready.connect(self._on_picture)
        self.setWindowTitle("My family")
        self.resize(980, 800)
        self._build_ui()
        self._refresh()

    # ── building ──
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)
        title, hint = QLabel("Who is in your family?"), QLabel(
            "Say who the people are, or just click everyone whose photos you want to keep. PhotoBrain "
            "remembers them for your next folders. What it knows about faces never leaves this PC.")
        theme.style_text(title, theme.TITLE_PT, bold=True)
        theme.style_text(hint, soft=True)
        hint.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(hint)
        self._card = NameCard()
        self._card.named.connect(self._name)
        self._card.not_family.connect(self._not_family)
        self._card.skipped.connect(self._skip)
        layout.addWidget(self._card)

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
        tile.set_name(self._name_of(person.number))
        tile.rename_requested.connect(self._ask_about)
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
        self._card.refresh_pictures()

    def wait_for_pictures(self) -> None:
        self._pool.waitForDone(10000)

    def done(self, result: int) -> None:
        self._pool.clear()
        self._pool.waitForDone(5000)
        super().done(result)

    # ── choosing ──
    def chosen(self) -> set[int]:
        return set(self._chosen)

    def names(self) -> dict[int, str]:
        """What each chosen person is called; nothing for those without a name."""
        return {n: name for n, name in self._names.items() if n in self._chosen}

    def renamed(self) -> dict[str, str]:
        """Old name to new, for people who stay the same person."""
        return dict(self._renamed)

    def strangers(self) -> set[int]:
        return self._strangers - self._chosen

    def _name_of(self, number: int) -> str:
        return self._names.get(number, "") if number in self._chosen else ""

    def _toggle(self, number: int) -> None:
        self._chosen ^= {number}
        self._asking = number if number in self._chosen and not self._names.get(number) else None
        self._refresh()

    # ── who is this? ──
    def _next_question(self) -> int | None:
        """Whom to ask about: the one just clicked, chosen people without a name, whoever
        is seen most, those who look like family, then the next most seen."""
        if self._asking is not None:
            return self._asking
        done = set(self.names()) | self._strangers | self._skipped
        often = [p.number for p in self._people.people if len(p.photo_ids) >= _WORTH_ASKING]
        for number in [*(n for n in often if n in self._chosen), *often[:_ASKED_FIRST],
                       *self._alike, *often[:_MOST_ASKED]]:
            if number not in done:
                return number
        return None

    def _show_question(self) -> None:
        number = self._next_question()
        self._card.setVisible(number is not None)
        if number is None:
            return
        person, here = self._by_number[number], self.names()
        known = [self._renamed.get(name, name) for name in self._people.known_names()]
        likely = [self._renamed.get(name, name) for name in self._people.likely_names(number, here)]
        taken = {name.casefold() for name in [*here.values(), *likely]}
        elsewhere = [name for name in dict.fromkeys(known) if name.casefold() not in taken]
        name = self._name_of(number)
        likely = [n for n in dict.fromkeys(likely) if not same_name(n, name)]
        self._card.ask(person, self._pictures, likely, elsewhere, here.values(), name)
        self._load_pictures([person])

    def _ask_about(self, number: int) -> None:
        self._asking = number
        self._refresh()

    def _name(self, number: int, name: str) -> None:
        here = {n: other for n, other in self.names().items() if n != number}
        everyone = [*here.values(), *(self._renamed.get(n, n) for n in self._people.known_names())]
        name = next((other for other in everyone if same_name(other, name)), name)      # one spelling each
        if any(same_name(other, name) and self._people.seen_together(number, n) for n, other in here.items()):
            self._card.show_problem(f"{name} is already somebody else in the same photo. Try another name.")
            return
        old = self._name_of(number)
        if old and not same_name(old, name) and name not in everyone and self._is_shared(number, old):
            same_person = self._ask_same_person(old, name)
            if same_person is None:
                return
            if same_person:
                self._rename(old, name)
        elif old and same_name(old, name):
            self._rename(old, name)
        self._chosen.add(number)
        self._names[number] = name
        self._strangers.discard(number)
        self._asking = None
        self._refresh()

    def _is_shared(self, number: int, name: str) -> bool:
        """Whether others here or in earlier folders go by this name too."""
        return (any(same_name(other, name) for n, other in self.names().items() if n != number)
                or any(same_name(self._renamed.get(n, n), name) for n in self._people.known_names()))

    def _rename(self, old: str, new: str) -> None:
        self._names = {n: new if same_name(name, old) else name for n, name in self._names.items()}
        self._renamed = {first: new if same_name(last, old) else last for first, last in self._renamed.items()}
        for name in self._people.known_names():
            if same_name(name, old):
                self._renamed.setdefault(name, new)

    def _ask_same_person(self, old: str, new: str) -> bool | None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("New Name or New Person?")
        box.setText(f"Is {new} the person you called {old} until now?")
        same = box.addButton(f"Yes, call {old} {new}", QMessageBox.AcceptRole)
        other = box.addButton(f"No, this isn't {old}", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(same)
        ask(box)
        return {same: True, other: False}.get(box.clickedButton())

    def _not_family(self, number: int) -> None:
        self._chosen.discard(number)
        self._strangers.add(number)
        self._asking = None
        self._refresh()

    def _skip(self, number: int) -> None:
        self._skipped.add(number)
        self._asking = None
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
                tile.set_name(self._name_of(number))
        # Somebody seen once is not worth a question: one photo at most hangs on it.
        self._alike = [n for n in self._people.look_alikes(self._chosen) if len(self._by_number[n].photo_ids) > 1]
        self._show_question()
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
        people = [self._by_number[n] for n in self._alike if n not in self._strangers][:_MOST_SUGGESTED]
        if not self._card.isHidden():
            people = []     # one question at a time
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
