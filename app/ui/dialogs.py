"""Dialogs for settings, apply confirmation, and undo results."""
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QPushButton,
    QDoubleSpinBox, QCheckBox, QDialogButtonBox, QFormLayout, QGroupBox,
    QMessageBox, QComboBox, QWidget, QProgressDialog,
)
from PySide6.QtCore import Qt

from app.ui import theme
from app.workers.task_worker import TaskWorker


# UX-14: plain-language grouping presets mapped to the raw pHash threshold.
# The number stays available under "Advanced" for power users.
GROUPING_PRESETS = [
    ("Only near-identical", 8),
    ("Similar shots (recommended)", 11),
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


def run_with_progress(parent, text: str, task):
    """Run `task(report)` in the background behind a progress window and return its
    result; an exception it ended with is raised here. The app stays responsive."""
    dialog = _Progress(text, "", 0, 0, parent)
    dialog.setCancelButton(None)
    dialog.setWindowTitle("PhotoBrain")
    dialog.setWindowModality(Qt.WindowModal)
    dialog.setMinimumWidth(420)
    dialog.setMinimumDuration(0)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    worker = TaskWorker(task)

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


class SettingsDialog(QDialog):
    def __init__(
        self,
        threshold: int = 11,
        keep_count: int = 2,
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
        group = QGroupBox("Grouping")
        group_layout = QVBoxLayout()

        # Plain-language preset picker (UX-14).
        preset_form = QFormLayout()
        self._preset_combo = QComboBox()
        for label_text, _value in GROUPING_PRESETS:
            self._preset_combo.addItem(label_text)
        self._preset_combo.addItem("Custom")  # last item = advanced value
        self._preset_combo.setToolTip(
            "How aggressively PhotoBrain groups similar photos together")
        preset_form.addRow("How to group photos:", self._preset_combo)

        self._keep_spin = QSpinBox()
        self._keep_spin.setRange(1, 10)
        self._keep_spin.setValue(keep_count)
        self._keep_spin.setToolTip("Number of best photos to suggest keeping per cluster")
        preset_form.addRow("Keep per group:", self._keep_spin)
        group_layout.addLayout(preset_form)

        # Advanced: the raw pHash threshold, hidden by default.
        self._advanced_check = QCheckBox("Advanced: set the exact match threshold")
        self._advanced_check.setStyleSheet("font-size: 11px; color: #555;")
        group_layout.addWidget(self._advanced_check)

        self._advanced_box = QWidget()
        adv_form = QFormLayout(self._advanced_box)
        adv_form.setContentsMargins(0, 0, 0, 0)
        self._threshold_spin = QSpinBox()
        self._threshold_spin.setRange(1, 30)
        self._threshold_spin.setValue(threshold)
        self._threshold_spin.setToolTip("Lower = stricter matching (fewer false positives)")
        adv_form.addRow("pHash threshold:", self._threshold_spin)
        adv_hint = QLabel("Lower = stricter (only near-identical). "
                          "Higher = broader grouping. Range: 1-30")
        adv_hint.setStyleSheet("font-size: 10px; color: #888;")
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
        event_group = QGroupBox("Event Grouping")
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
        event_form.addRow("Event gap:", self._event_gap_spin)

        event_hint = QLabel("Smaller gaps create more events.\n"
                            "Larger gaps merge nearby shooting sessions.")
        event_hint.setStyleSheet("font-size: 10px; color: #888;")
        event_form.addRow("", event_hint)

        event_group.setLayout(event_form)
        layout.addWidget(event_group)

        # Detection group
        detect_group = QGroupBox("Detection")
        detect_form = QFormLayout()

        self._face_checkbox = QCheckBox("Enable face detection")
        self._face_checkbox.setChecked(face_detection_enabled)
        self._face_checkbox.setToolTip(
            "Detect faces in photos to boost quality scores and enable face filters"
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
        detect_form.addRow("Face confidence:", self._face_conf_spin)
        self._face_conf_spin.setEnabled(face_detection_enabled)
        self._face_checkbox.toggled.connect(self._face_conf_spin.setEnabled)

        detect_group.setLayout(detect_form)
        layout.addWidget(detect_group)

        # Storage group — thumbnail/preview cache management
        storage_group = QGroupBox("Storage")
        storage_layout = QVBoxLayout()
        self._cache_label = QLabel()
        self._cache_label.setStyleSheet("font-size: 11px; color: #666;")
        storage_layout.addWidget(self._cache_label)
        self._clear_cache_btn = QPushButton("Clear Cache")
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

        # Mode info
        mode_label = QLabel("Mode: Assisted (review all suggestions before apply)")
        mode_label.setStyleSheet("font-size: 11px; color: #666; margin-top: 8px;")
        layout.addWidget(mode_label)

        # Buttons
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _refresh_cache_label(self):
        if not self._source_folder:
            self._cache_label.setText("Cache: scan a folder first")
            self._clear_cache_btn.setEnabled(False)
            return
        from app.core.thumbnails import image_cache_bytes
        size = image_cache_bytes(self._source_folder)
        self._cache_label.setText(f"Thumbnail cache: {_format_bytes(size)}")
        self._clear_cache_btn.setEnabled(size > 0)

    def _on_clear_cache(self):
        from app.core.thumbnails import clear_image_caches
        freed = clear_image_caches(self._source_folder)
        self._refresh_cache_label()
        QMessageBox.information(
            self, "Cache Cleared",
            f"Freed {_format_bytes(freed)} of thumbnail cache.\n\n"
            "Thumbnails rebuild automatically the next time you view photos. "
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

    def keep_count(self) -> int:
        return self._keep_spin.value()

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
            return f"{count:,} photo{'' if count == 1 else 's'}{total}"

        line("Sort your photos now?", theme.TITLE_PT - 4, bold=True)
        layout.addSpacing(4)
        if keep > 0:
            line(f"Keep: {photos(keep, keep_bytes)}, moved to the folder 03_KEEP")
        if archive > 0:
            line(f"Set aside: {photos(archive, archive_bytes)}, moved to a separate folder")
        if delete > 0:
            line(f"Recycle Bin: {photos(delete, delete_bytes)}", bold=True)
        if review > 0:
            line(f"Not decided: {photos(review, 0)}, left where they are")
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
                "background: #eee; padding: 2px 6px; border-radius: 3px;")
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
            skip_label.setStyleSheet("color: #FF9800;")
            layout.addWidget(skip_label)

        layout.addSpacing(10)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
