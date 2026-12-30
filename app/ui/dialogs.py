"""Dialogs for settings, apply confirmation, and undo results."""
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QPushButton,
    QDoubleSpinBox, QCheckBox, QDialogButtonBox, QFormLayout, QGroupBox,
    QMessageBox, QComboBox, QWidget, QProgressDialog,
)
from PySide6.QtCore import Qt

from app.core.arrange import Arrange
from app.core.models import DEFAULT_PHASH_THRESHOLD
from app.ui import theme
from app.util.recycle_bin import recycle_bin_room
from app.workers.task_worker import TaskWorker


# UX-14: plain-language grouping presets mapped to the raw pHash threshold.
# The number stays available under "Advanced" for power users.
GROUPING_PRESETS = [
    ("Only near-identical", 8),
    ("Similar shots (recommended)", DEFAULT_PHASH_THRESHOLD),
    ("Loose grouping", 24),
]


def _format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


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
    dialog.exec()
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
        threshold: int = DEFAULT_PHASH_THRESHOLD,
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

        # Clustering group
        group = QGroupBox("Similar photos")
        group_layout = QVBoxLayout()

        # Plain-language preset picker (UX-14).
        preset_form = QFormLayout()
        self._preset_combo = QComboBox()
        for label_text, _value in GROUPING_PRESETS:
            self._preset_combo.addItem(label_text)
        self._preset_combo.addItem("Custom")  # last item = advanced value
        self._preset_combo.setToolTip(
            "How alike photos must be to appear as one group in the detailed review")
        preset_form.addRow("Group in detailed review:", self._preset_combo)

        group_layout.addLayout(preset_form)

        # Advanced: the raw pHash threshold, hidden by default.
        self._advanced_check = QCheckBox("Set the exact limit")
        theme.style_check(self._advanced_check)
        group_layout.addWidget(self._advanced_check)

        self._advanced_box = QWidget()
        adv_form = QFormLayout(self._advanced_box)
        adv_form.setContentsMargins(0, 0, 0, 0)
        self._threshold_spin = QSpinBox()
        self._threshold_spin.setRange(1, 30)
        self._threshold_spin.setValue(threshold)
        self._threshold_spin.setToolTip("Lower: photos must be more alike")
        adv_form.addRow("Largest difference:", self._threshold_spin)
        adv_hint = QLabel("From 1 (nearly identical) to 30 (loosely alike).")
        theme.style_text(adv_hint, theme.SMALL_PT, soft=True)
        adv_form.addRow("", adv_hint)
        self._advanced_box.setVisible(False)
        group_layout.addWidget(self._advanced_box)

        self._advanced_check.toggled.connect(self._advanced_box.setVisible)
        self._preset_combo.activated.connect(self._on_preset_chosen)
        self._threshold_spin.valueChanged.connect(self._sync_preset_to_threshold)
        self._sync_preset_to_threshold(threshold)

        group.setLayout(group_layout)
        layout.addWidget(group)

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

        # Storage group — thumbnail/preview cache management
        storage_group = QGroupBox("Storage")
        storage_layout = QVBoxLayout()
        self._cache_label = QLabel()
        theme.style_text(self._cache_label, theme.SMALL_PT, soft=True)
        storage_layout.addWidget(self._cache_label)
        self._clear_cache_btn = QPushButton("Clear small previews")
        self._clear_cache_btn.setToolTip(
            "Delete cached thumbnails and previews for this folder. They "
            "rebuild automatically the next time you view photos. Your "
            "photos and review progress are not affected."
        )
        self._clear_cache_btn.clicked.connect(self._on_clear_cache)
        storage_layout.addWidget(self._clear_cache_btn)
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

    def _on_clear_cache(self):
        from app.core.thumbnails import clear_image_caches
        freed = clear_image_caches(self._source_folder)
        self._refresh_cache_label()
        QMessageBox.information(
            self, "Previews cleared",
            f"Freed {_format_bytes(freed)}.\n\n"
            "Previews rebuild automatically the next time you view photos. "
            "Your photos and review progress were not affected.",
        )

    def _on_preset_chosen(self, index: int):
        """User picked a named preset — push its value into the threshold."""
        if 0 <= index < len(GROUPING_PRESETS):
            self._threshold_spin.setValue(GROUPING_PRESETS[index][1])
        # "Custom" (last item) leaves the threshold as-is.

    def _sync_preset_to_threshold(self, value: int):
        """Reflect the current threshold in the preset combo — a preset name
        if it matches one exactly, otherwise 'Custom'."""
        for i, (_label, preset_value) in enumerate(GROUPING_PRESETS):
            if value == preset_value:
                self._preset_combo.setCurrentIndex(i)
                return
        self._preset_combo.setCurrentIndex(self._preset_combo.count() - 1)  # Custom

    def threshold(self) -> int:
        return self._threshold_spin.value()

    def event_gap_hours(self) -> float:
        return self._event_gap_spin.value()

    def face_detection_enabled(self) -> bool:
        return self._face_checkbox.isChecked()

    def face_min_confidence(self) -> float:
        return self._face_conf_spin.value() / 100.0


class ApplyConfirmDialog(QDialog):
    def __init__(
        self, keep: int, archive: int, delete: int, review: int, parent=None,
        last_copy_delete_count: int = 0,
        keep_bytes: int = 0, archive_bytes: int = 0, delete_bytes: int = 0,
        not_photos: int = 0, noun: str = "photo", arrange: Arrange = Arrange.TOGETHER, source_folder: str = "",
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
            line(f"Set aside: {photos(archive, archive_bytes)}, moved to 05_SET_ASIDE (exact copies to 04_DUPLICATES)")
        if not_photos > 0:
            line(f"{not_photos:,} of them {'is a screenshot, document or graphic: that goes' if not_photos == 1 else 'are screenshots, documents and graphics: those go'}"
                 " to 06_NOT_PHOTOS", soft=True)
        if delete > 0:
            line(f"Recycle Bin: {photos(delete, delete_bytes)}", bold=True)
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

        if last_copy_delete_count > 0:
            noun = "file" if last_copy_delete_count == 1 else "files"
            last_copy_warning = QLabel(
                f"Last-copy warning: {last_copy_delete_count} {noun} belong "
                "to photos whose every scanned byte-for-byte copy is marked "
                "DELETE. No scanned copy will remain outside the Recycle Bin."
            )
            last_copy_warning.setWordWrap(True)
            last_copy_warning.setStyleSheet(
                "font-size: 12px; color: #B71C1C; font-weight: bold; "
                "padding: 8px; background-color: #FFCDD2; "
                "border: 1px solid #EF5350; border-radius: 4px;"
            )
            layout.addWidget(last_copy_warning)
            layout.addSpacing(6)

        if delete > 0:
            if source_folder and recycle_bin_room(source_folder) == 0:
                line("This drive has no Recycle Bin: Windows deletes these photos for good.", bold=True)
            freed = f"Frees ~{_format_bytes(delete_bytes)} once you empty the Recycle Bin. " if delete_bytes else ""
            line(f"{freed}Photos in the Recycle Bin can only be brought back from Windows. "
                 "Everything else you can put back from PhotoBrain.", soft=True)
        else:
            line("Nothing is deleted, and you can put every photo back afterwards.", soft=True)
        layout.addSpacing(10)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        ok_btn.setText("Sort my photos")
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        theme.style_primary(ok_btn)
        theme.style_secondary(cancel_btn)
        # UX-10: when deletes are involved, don't let a stray Enter confirm the
        # dialog straight into the Recycle Bin — make Cancel the default so the
        # user must deliberately click Apply.
        if delete > 0:
            ok_btn.setAutoDefault(False)
            ok_btn.setDefault(False)
            cancel_btn.setAutoDefault(True)
            cancel_btn.setDefault(True)
            cancel_btn.setFocus()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


    def arrange(self) -> Arrange:
        return Arrange(self._arrange.currentData())


class ShortcutsHelpDialog(QDialog):
    """Lists the review keyboard shortcuts so they're discoverable."""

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
