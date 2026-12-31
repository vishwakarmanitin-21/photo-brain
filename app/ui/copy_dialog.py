"""Copy to another folder: which photos, how arranged, and where to (FEAT-14, FEAT-16).

Widgets only: grouping and copying are app.core.copy_out.
"""
import os
import shutil
from typing import Mapping, Optional

from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QRadioButton, QVBoxLayout,
)

from app.core.arrange import Arrange
from app.core.auto_shortlist import Suggestion
from app.core.copy_out import Group, group_photos
from app.core.models import Photo
from app.ui import theme
from app.ui.dialogs import _format_bytes

ARRANGE_TEXT = {
    Arrange.TOGETHER: "All in one folder",
    Arrange.EVENTS: "A folder for each event, named by its date",
    Arrange.ORIGINAL: "In the folders they are in now",
}
_GROUP_TEXT = {
    Group.BEST: "The photos you keep",
    Group.REST: "The other ones: repeats and weaker shots",
    Group.CHECK: "The ones PhotoBrain is not sure about",
}
_REST_FAMILY = "The other photos of your family"


class CopyDialog(QDialog):
    def __init__(self, photos: list[Photo], suggestions: Mapping[str, Suggestion], only_family: bool, source_folder: str,
                 arrange: Arrange = Arrange.TOGETHER, target: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Copy to Another Folder")
        self.setMinimumWidth(560)
        self._photos, self._suggestions, self._only_family = photos, suggestions, only_family
        self._source = os.path.normcase(os.path.abspath(source_folder))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(6)

        def line(text: str, size: int = theme.BODY_PT, bold: bool = False, soft: bool = False) -> QLabel:
            label = QLabel(text)
            label.setWordWrap(True)
            theme.style_text(label, size, bold, soft)
            layout.addWidget(label)
            return label

        line("Copy photos to another folder", theme.TITLE_PT - 4, bold=True)
        line("The photos stay where they are, too. Exact copies and screenshots that are set aside are left out"
             + (", and so are photos without your family." if only_family else "."), soft=True)
        layout.addSpacing(8)

        line("Which ones", bold=True)
        self._group_boxes: dict[Group, QCheckBox] = {}
        for group in Group:
            box = QCheckBox()
            theme.style_check(box)
            box.setChecked(only_family or group == Group.BEST)
            box.toggled.connect(self._refresh)
            self._group_boxes[group] = box
            layout.addWidget(box)
        self._folders_note = line("", soft=True)
        layout.addSpacing(8)

        line("How to arrange them", bold=True)
        self._arrange_group = QButtonGroup(self)
        self._arrange_buttons: dict[Arrange, QRadioButton] = {}
        for choice, text in ARRANGE_TEXT.items():
            button = QRadioButton(text)
            theme.style_radio(button)
            button.setChecked(choice == arrange)
            self._arrange_group.addButton(button)
            self._arrange_buttons[choice] = button
            layout.addWidget(button)
        layout.addSpacing(8)

        line("Where to", bold=True)
        row = QHBoxLayout()
        self._target = QLineEdit(target)
        self._target.setPlaceholderText("Choose a folder")
        self._target.setAccessibleName("Folder to copy to")
        theme.style_field(self._target)
        self._target.textChanged.connect(self._refresh)
        browse = QPushButton("Choose…")
        theme.style_secondary(browse)
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        row.addWidget(self._target, 1)
        row.addWidget(browse)
        layout.addLayout(row)
        self._note = line("", soft=True)
        layout.addSpacing(8)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok = buttons.button(QDialogButtonBox.Ok)
        self._ok.setText("Copy")
        theme.style_primary(self._ok)
        theme.style_secondary(buttons.button(QDialogButtonBox.Cancel))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()

    # ── what was chosen ──
    def groups(self) -> dict[Group, list[Photo]]:
        wanted = [group for group, box in self._group_boxes.items() if box.isChecked()]
        return group_photos(self._photos, self._suggestions, wanted, self._only_family)

    def arrange(self) -> Arrange:
        return next(choice for choice, button in self._arrange_buttons.items() if button.isChecked())

    def target(self) -> str:
        return os.path.normpath(self._target.text().strip())

    # ── keeping it up to date ──
    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Copy the photos into this folder", self._target.text().strip() or self._source)
        if folder:
            self._target.setText(os.path.normpath(folder))

    def _refresh(self) -> None:
        chosen = self.groups()
        everything = group_photos(self._photos, self._suggestions, Group, self._only_family)
        for group, box in self._group_boxes.items():
            photos = chosen.get(group, everything[group])
            text = _REST_FAMILY if group == Group.REST and self._only_family else _GROUP_TEXT[group]
            box.setText(f"{text}: {len(photos):,} ({_format_bytes(_size(photos))})" if photos else f"{text}: none")
        filled = [group.value for group, photos in chosen.items() if photos]
        self._folders_note.setText(f"Each kind goes into a folder of its own: {', '.join(filled)}." if len(filled) > 1 else "")
        self._folders_note.setVisible(len(filled) > 1)

        photos = [photo for some in chosen.values() for photo in some]
        problem = self._problem(photos)
        self._note.setText(problem or f"{len(photos):,} to copy, {_format_bytes(_size(photos))}. "
                                      f"{_format_bytes(self._room())} free there.")
        self._ok.setEnabled(problem is None)

    def _problem(self, photos: list[Photo]) -> Optional[str]:
        """Why this can't be copied as it is, in the user's words, or None."""
        if not photos:
            return "There is nothing to copy. Tick at least one kind that has photos."
        if not self._target.text().strip():
            return "Choose the folder to copy to."
        target = os.path.normcase(os.path.abspath(self.target()))
        if not os.path.isabs(self._target.text().strip()) or self._room() is None:
            return "This folder can't be reached. Choose another one."
        if target == self._source or target.startswith(self._source.rstrip(os.sep) + os.sep):
            return "Choose a folder outside the one you are sorting. The copies would be sorted along with it."
        if _size(photos) > self._room():
            return (f"There isn't enough room: {_format_bytes(_size(photos))} to copy, "
                    f"{_format_bytes(self._room())} free there.")
        return None

    def _room(self) -> Optional[int]:
        """Free space where the folder is or will be, or None if it can't be reached."""
        folder = os.path.abspath(self.target())
        while not os.path.isdir(folder):
            above = os.path.dirname(folder)
            if above == folder:
                return None
            folder = above
        try:
            return shutil.disk_usage(folder).free
        except OSError:
            return None


def _size(photos: list[Photo]) -> int:
    return sum(p.file_size or 0 for p in photos)
