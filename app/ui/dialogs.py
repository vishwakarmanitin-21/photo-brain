"""Dialogs for settings, apply confirmation, and undo results."""
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QPushButton,
    QDoubleSpinBox, QCheckBox, QDialogButtonBox, QFormLayout, QGroupBox,
    QMessageBox, QComboBox, QWidget, QProgressDialog,
)
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices

from app.core.arrange import Arrange
from app.ui import theme
from app.util.paths import get_log_dir
from app.workers.task_worker import TaskWorker


def _format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def ask(window: QDialog) -> int:
    """Show a window, wait until it is closed, and free it. Closing alone only hides it:
    it would stay in memory with every picture it has shown, until PhotoBrain is closed.
    What was chosen can still be read in the function that asked."""
    try:
        return window.exec()
    finally:
        window.deleteLater()


class _Progress(QProgressDialog):
    """Can't be dismissed: the files are moving whether or not it is shown."""

    def reject(self):
        pass

    def closeEvent(self, event):
        event.ignore()


def run_with_progress(parent, text: str, task, can_stop: bool = False):
    """Run `task(report)` in the background behind a progress window and return its
    result; an exception it ended with is raised here. The app stays responsive. With
    `can_stop` there is a Stop button, which ends it with TaskStopped."""
    dialog = _Progress(text, "", 0, 0, parent)
    dialog.setWindowTitle("PhotoBrain")
    dialog.setWindowModality(Qt.WindowModal)
    dialog.setMinimumWidth(420)
    dialog.setMinimumDuration(0)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    worker = TaskWorker(task)
    if can_stop:
        stop = QPushButton("Stop")
        stop.clicked.connect(lambda: (worker.stop(), stop.setEnabled(False)))
        dialog.setCancelButton(stop)
        dialog.canceled.disconnect()        # stays open until the work has really ended
    else:
        dialog.setCancelButton(None)

    def show_progress(done: int, total: int):
        dialog.setMaximum(total)
        dialog.setValue(done)
        dialog.setLabelText(f"{text}\n{done:,} of {total:,}")

    worker.progress_updated.connect(show_progress)
    worker.finished.connect(lambda: dialog.done(0))
    worker.start()
    ask(dialog)
    worker.wait()
    if worker.error is not None:
        raise worker.error
    return worker.result


_SORT_ARRANGE_TEXT = {
    Arrange.TOGETHER: "All together in each folder",
    Arrange.EVENTS: "With a folder for each event, named by its date",
    Arrange.ORIGINAL: "In the same folders as now",
}


class FreeSpaceDialog(QDialog):
    """Asks before the set-aside photos go to the Recycle Bin (FEAT-21)."""

    def __init__(self, count: int, size: int, look, room: int | None, parent=None):
        """`look`: opens the folder with them. `room`: what the Recycle Bin holds."""
        super().__init__(parent)
        self.setWindowTitle("Free Up Space")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(8)

        def line(text: str, size_pt: int = theme.BODY_PT, bold: bool = False, soft: bool = False):
            label = QLabel(text)
            label.setWordWrap(True)
            theme.style_text(label, size_pt, bold, soft)
            layout.addWidget(label)

        self.possible = room != 0
        photos = f"{count:,} set-aside photo{'' if count == 1 else 's'}"
        if self.possible:
            line(f"Move {photos} to the Recycle Bin?", theme.TITLE_PT - 4, bold=True)
            line(f"This frees {_format_bytes(size)} once you empty the Recycle Bin. The photos you keep, and "
                 "everything in 06_NOT_PHOTOS, stay where they are.")
            line("PhotoBrain can't put them back afterwards. You can, from the Recycle Bin, until it is emptied. "
                 "If you are not sure, look at them first, or leave them for some weeks.", soft=True)
            if room is not None and size > room:
                line(f"They don't all fit: the Recycle Bin of this drive holds {_format_bytes(room)}. "
                     "Windows would delete the rest for good.", bold=True)
        else:
            line("This drive has no Recycle Bin", theme.TITLE_PT - 4, bold=True)
            line(f"Windows would delete the {photos} for good, so PhotoBrain doesn't. To free the "
                 f"{_format_bytes(size)}, delete the folders 04_DUPLICATES and 05_SET_ASIDE yourself.")
        layout.addSpacing(10)

        row = QHBoxLayout()
        look_btn = QPushButton("Look at them first")
        look_btn.clicked.connect(lambda: look())
        cancel = QPushButton("Cancel" if self.possible else "Close")
        cancel.clicked.connect(self.reject)
        for button in (look_btn, cancel):
            theme.style_secondary(button)
        row.addWidget(look_btn)
        row.addStretch(1)
        self.move_btn = QPushButton("Move to the Recycle Bin")
        theme.style_primary(self.move_btn)
        self.move_btn.setAutoDefault(False)
        self.move_btn.setVisible(self.possible)
        self.move_btn.clicked.connect(self.accept)
        row.addWidget(self.move_btn)
        row.addWidget(cancel)
        layout.addLayout(row)
        cancel.setDefault(True)     # a stray Enter must not do it
        cancel.setFocus()


class SettingsDialog(QDialog):
    def __init__(
        self,
        event_gap_hours: float = 4.0,
        face_detection_enabled: bool = True,
        parent=None,
        source_folder: str = "",
        face_min_confidence: float = 0.5,
    ):
        super().__init__(parent)
        self._source_folder = source_folder
        self.setWindowTitle("Settings")
        self.setMinimumWidth(350)

        layout = QVBoxLayout(self)

        # Events group
        event_group = QGroupBox("Events")
        event_form = QFormLayout()

        self._event_gap_spin = QDoubleSpinBox()
        self._event_gap_spin.setRange(0.5, 48.0)
        self._event_gap_spin.setSingleStep(0.5)
        self._event_gap_spin.setDecimals(1)
        self._event_gap_spin.setValue(event_gap_hours)
        self._event_gap_spin.setSuffix(" hours")
        self._event_gap_spin.setToolTip(
            "Photos separated by more than this gap start a new event"
        )
        event_form.addRow("New event after:", self._event_gap_spin)

        event_hint = QLabel("Without a photo for this long, the next one starts a new event.")
        theme.style_text(event_hint, theme.SMALL_PT, soft=True)
        event_form.addRow("", event_hint)

        event_group.setLayout(event_form)
        layout.addWidget(event_group)

        # Detection group
        detect_group = QGroupBox("Faces")
        detect_form = QFormLayout()

        self._face_checkbox = QCheckBox("Look for faces")
        theme.style_check(self._face_checkbox)
        self._face_checkbox.setChecked(face_detection_enabled)
        self._face_checkbox.setToolTip(
            "Judge focus, open eyes and smiles on the people in each photo. Off is faster."
        )
        detect_form.addRow(self._face_checkbox)

        # QUAL-01: how sure the app must be before counting something as a face.
        self._face_conf_spin = QSpinBox()
        self._face_conf_spin.setRange(10, 95)
        self._face_conf_spin.setSuffix(" %")
        self._face_conf_spin.setValue(round(face_min_confidence * 100))
        self._face_conf_spin.setToolTip(
            "How sure the app must be that something is a face before it counts. "
            "Higher = fewer false faces (e.g. patterns mistaken for faces); "
            "lower = catches more faint or distant faces.")
        detect_form.addRow("How sure before it counts:", self._face_conf_spin)
        self._face_conf_spin.setEnabled(face_detection_enabled)
        self._face_checkbox.toggled.connect(self._face_conf_spin.setEnabled)

        detect_group.setLayout(detect_form)
        layout.addWidget(detect_group)

        # Storage group: small pictures and the log
        storage_group = QGroupBox("Storage")
        storage_layout = QVBoxLayout()
        self._cache_label = QLabel()
        theme.style_text(self._cache_label, theme.SMALL_PT, soft=True)
        storage_layout.addWidget(self._cache_label)
        self._clear_cache_btn = QPushButton("Clear small previews")
        self._clear_cache_btn.setToolTip(
            "Delete the small pictures kept for this folder. They are made again the "
            "next time you open it. Your photos and your choices are not affected.")
        self._clear_cache_btn.clicked.connect(self._on_clear_cache)
        storage_layout.addWidget(self._clear_cache_btn)
        self._log_btn = QPushButton("Open the log folder")
        self._log_btn.setToolTip("What PhotoBrain did in this folder, and which files it moved where")
        self._log_btn.setEnabled(bool(source_folder))
        self._log_btn.clicked.connect(self._open_logs)
        storage_layout.addWidget(self._log_btn)
        storage_group.setLayout(storage_layout)
        layout.addWidget(storage_group)
        self._refresh_cache_label()

        # Buttons
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _refresh_cache_label(self):
        if not self._source_folder:
            self._cache_label.setText("No folder scanned yet")
            self._clear_cache_btn.setEnabled(False)
            return
        from app.core.thumbnails import image_cache_bytes
        size = image_cache_bytes(self._source_folder)
        self._cache_label.setText(f"Small previews: {_format_bytes(size)}")
        self._clear_cache_btn.setEnabled(size > 0)

    def _open_logs(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(get_log_dir(self._source_folder)))

    def _on_clear_cache(self):
        from app.core.thumbnails import clear_image_caches
        freed = clear_image_caches(self._source_folder)
        self._refresh_cache_label()
        QMessageBox.information(
            self, "Previews cleared",
            f"Freed {_format_bytes(freed)}.\n\n"
            "They are made again the next time you open the folder. "
            "Your photos and your choices were not affected.",
        )

    def event_gap_hours(self) -> float:
        return self._event_gap_spin.value()

    def face_detection_enabled(self) -> bool:
        return self._face_checkbox.isChecked()

    def face_min_confidence(self) -> float:
        return self._face_conf_spin.value() / 100.0


class ApplyConfirmDialog(QDialog):
    def __init__(
        self, keep: int, archive: int, review: int, parent=None, keep_bytes: int = 0, archive_bytes: int = 0,
        not_photos: int = 0, noun: str = "photo", arrange: Arrange = Arrange.TOGETHER,
    ):
        super().__init__(parent)
        self.setWindowTitle("Sort Photos")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(8)

        def line(text: str, size: int = theme.BODY_PT, bold: bool = False, soft: bool = False):
            label = QLabel(text)
            label.setWordWrap(True)
            theme.style_text(label, size, bold, soft)
            layout.addWidget(label)

        def photos(count: int, size: int) -> str:
            total = f" ({_format_bytes(size)})" if size else ""
            return f"{count:,} {noun}{'' if count == 1 else 's'}{total}"

        line("Sort your photos now?", theme.TITLE_PT - 4, bold=True)
        layout.addSpacing(4)
        if keep > 0:
            line(f"Keep: {photos(keep, keep_bytes)}, moved to the folder 03_KEEP")
        if archive > 0:
            line(f"Set aside: {photos(archive, archive_bytes)}, moved to 05_SET_ASIDE (spare copies to 04_DUPLICATES)")
        if not_photos > 0:
            line(f"{not_photos:,} of them {'is a screenshot, document or graphic: that goes' if not_photos == 1 else 'are screenshots, documents and graphics: those go'}"
                 " to 06_NOT_PHOTOS", soft=True)
        if review > 0:
            line(f"Not decided: {photos(review, 0)}, left where they are")
        self._arrange = QComboBox()
        for choice, text in _SORT_ARRANGE_TEXT.items():
            self._arrange.addItem(text, choice.value)
        self._arrange.setCurrentIndex(list(_SORT_ARRANGE_TEXT).index(arrange))
        self._arrange.setAccessibleName("How to arrange the photos in the folders")
        if keep or archive:
            layout.addSpacing(4)
            line("Arrange them:")
            layout.addWidget(self._arrange)
        layout.addSpacing(6)
        line("Nothing is deleted, and you can put every photo back afterwards.", soft=True)
        layout.addSpacing(10)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        ok_btn.setText("Sort my photos")
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        theme.style_primary(ok_btn)
        theme.style_secondary(cancel_btn)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def arrange(self) -> Arrange:
        return Arrange(self._arrange.currentData())


class ShortcutsHelpDialog(QDialog):
    """Lists what the keys do, for the screen in use."""

    def __init__(self, shortcuts: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Keyboard Shortcuts")
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)

        title = QLabel("Keyboard Shortcuts")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)
        layout.addSpacing(6)

        grid = QFormLayout()
        grid.setHorizontalSpacing(18)
        for keys, description in shortcuts:
            key_label = QLabel(keys)
            key_label.setStyleSheet(
                "font-family: Consolas, monospace; font-weight: bold; "
                "background: palette(base); color: palette(text); padding: 2px 6px; border-radius: 3px;")
            grid.addRow(key_label, QLabel(description))
        layout.addLayout(grid)

        layout.addSpacing(10)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class UndoResultDialog(QDialog):
    def __init__(self, restored: int, skipped: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Undo Complete")
        self.setMinimumWidth(350)

        layout = QVBoxLayout(self)

        title = QLabel("Undo Results")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        layout.addSpacing(10)

        layout.addWidget(QLabel(f"  {restored} files restored to original locations"))

        if skipped > 0:
            skip_label = QLabel(
                f"  {skipped} files could not be restored (missing or conflicts)"
            )
            theme.style_text(skip_label, bold=True)
            layout.addWidget(skip_label)

        layout.addSpacing(10)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
