"""One question at a time: "Who is this?", answered with a click or by typing (FEAT-09).

Widgets only. Whom to ask about, and what an answer means, is the people dialog.
"""
from typing import Iterable

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import (
    QCompleter, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from app.core.family import Person
from app.core.models import Face
from app.ui import theme
from app.ui.wrap_layout import WrapLayout

RELATIONS = ("Me", "Wife", "Husband", "Son", "Daughter", "Mom", "Dad", "Brother", "Sister",
             "Mother-in-law", "Father-in-law")
_MORE_RELATIONS = ("Grandmother", "Grandfather", "Uncle", "Aunt", "Cousin", "Nephew", "Niece", "Friend")
_FACE, _FACES, _GAP = 104, 3, 6
_LONGEST = 40


def clean_name(text: str) -> str:
    return " ".join(text.split())[:_LONGEST].strip()


class _FaceStrip(QWidget):
    """Up to three faces of one person, side by side."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.person: Person | None = None
        self.pictures: dict[tuple[str, Face], QImage] = {}
        self.setFixedSize(QSize(_FACES * _FACE + (_FACES - 1) * _GAP, _FACE))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for n, key in enumerate(self.person.examples[:_FACES] if self.person else ()):
            place = QRect(n * (_FACE + _GAP), 0, _FACE, _FACE)
            shape = QPainterPath()
            shape.addRoundedRect(place, 8, 8)
            painter.setClipPath(shape)
            painter.fillRect(place, self.palette().color(QPalette.AlternateBase))
            if key in self.pictures:
                painter.drawImage(place, self.pictures[key])


class _NameField(QLineEdit):
    """Enter gives the name; it must not press the dialog's own button as well."""

    def keyPressEvent(self, event) -> None:
        super().keyPressEvent(event)
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.accept()


class NameCard(QFrame):
    named = Signal(int, str)        # person, name or relation
    not_family = Signal(int)
    skipped = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.person: Person | None = None
        self.setObjectName("nameCard")
        self.setStyleSheet(f"#nameCard {{ background: palette(base); border: 2px solid {theme.accent()}; border-radius: 10px; }}")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(18)
        self._faces = _FaceStrip()
        row.addWidget(self._faces, 0, Qt.AlignTop)

        answers = QVBoxLayout()
        answers.setSpacing(8)
        head = QHBoxLayout()
        self.title, self.count = QLabel(), QLabel()
        theme.style_text(self.title, theme.HEADING_PT + 2, bold=True)
        theme.style_text(self.count, soft=True)
        head.addWidget(self.title)
        head.addSpacing(6)
        head.addWidget(self.count, 1, Qt.AlignLeft | Qt.AlignBottom)
        self._stranger_btn, self._skip_btn = QPushButton("Not family"), QPushButton("Skip")
        self._stranger_btn.setToolTip("Don't keep photos because of this person, and don't ask about them again")
        self._skip_btn.setToolTip("Decide later")
        self._stranger_btn.clicked.connect(lambda: self.not_family.emit(self.person.number))
        self._skip_btn.clicked.connect(lambda: self.skipped.emit(self.person.number))
        for button in (self._stranger_btn, self._skip_btn):
            theme.style_link(button)
            button.setAutoDefault(False)
            head.addWidget(button)
        answers.addLayout(head)

        self._chips_box = QWidget()
        self._chips = WrapLayout(6, self._chips_box)
        answers.addWidget(self._chips_box)

        typed = QHBoxLayout()
        self.field = _NameField()
        self.field.setPlaceholderText("Or type a name or relation")
        self.field.setAccessibleName("Name or relation")
        self.field.setMaxLength(_LONGEST)
        self.field.setMaximumWidth(280)
        theme.style_field(self.field)
        self._add_btn = QPushButton("Add")
        self._add_btn.setAutoDefault(False)
        self._add_btn.setEnabled(False)
        theme.style_secondary(self._add_btn)
        self.field.textChanged.connect(self._on_typed)
        self.field.returnPressed.connect(self._give_typed)
        self._add_btn.clicked.connect(self._give_typed)
        self._problem = QLabel()
        theme.style_text(self._problem, bold=True)
        self._problem.setWordWrap(True)
        self.field.setMinimumWidth(280)
        typed.addWidget(self.field)
        typed.addWidget(self._add_btn)
        typed.addSpacing(8)
        typed.addWidget(self._problem, 1)
        typed.addStretch(0)
        answers.addLayout(typed)
        answers.addStretch(1)
        row.addLayout(answers, 1)

    def ask(self, person: Person, pictures: dict, likely: Iterable[str], others: Iterable[str],
            in_use: Iterable[str] = (), name: str = "") -> None:
        """Ask about a person. `likely` names come first, then `others`, family not seen here
        yet. Names `in_use` for somebody else here can still be typed."""
        likely, others, in_use = list(likely), list(others), list(in_use)
        self.person = person
        self._faces.person, self._faces.pictures = person, pictures
        self._faces.update()
        self.title.setText(f"What should {name} be called?" if name
                           else f"Is this {likely[0]}?" if likely else "Who is this?")
        photos = len(person.photo_ids)
        self.count.setText(f"In {photos:,} photo{'' if photos == 1 else 's'}")
        while self._chips.count():
            chip = self._chips.takeAt(0).widget()
            chip.hide()
            chip.deleteLater()      # it may be the one just clicked
        taken = {n.casefold() for n in [*likely, *others, *in_use, name]}
        for n in likely:
            self._add_chip(n, f"Yes, {n}" if n == likely[0] and not name else n, theme.style_primary)
        for n in [*others, *(r for r in RELATIONS if r.casefold() not in taken)]:
            if n != name:
                self._add_chip(n, n, theme.style_secondary)
        self._chips_box.updateGeometry()
        completer = QCompleter(list(dict.fromkeys([*likely, *others, *in_use, *RELATIONS, *_MORE_RELATIONS])), self.field)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.field.setCompleter(completer)
        self.field.setText(name)
        self.field.selectAll()
        self.field.setFocus()
        self.show_problem("")

    def _add_chip(self, name: str, text: str, style) -> None:
        chip = QPushButton(text)
        style(chip)
        chip.setAutoDefault(False)
        chip.setCursor(Qt.PointingHandCursor)
        chip.clicked.connect(lambda: self._give(name))
        self._chips.addWidget(chip)

    def show_problem(self, text: str) -> None:
        self._problem.setText(text)
        self._problem.setVisible(bool(text))

    def refresh_pictures(self) -> None:
        self._faces.update()

    def _on_typed(self, text: str) -> None:
        self._add_btn.setEnabled(bool(clean_name(text)))
        self.show_problem("")

    def _give_typed(self) -> None:
        self._give(clean_name(self.field.text()))

    def _give(self, name: str) -> None:
        if name and self.person is not None:
            self.named.emit(self.person.number, name)
