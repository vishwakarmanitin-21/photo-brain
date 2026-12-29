"""Setup/Home view — folder selection and scan trigger."""
import os

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget
from PySide6.QtCore import Signal, Qt, QThread

from app.ui import theme
from app.util.paths import has_existing_session, SUPPORTED_EXTENSIONS, SKIP_DIRS

_COLUMN_WIDTH = 600


class _FolderCountWorker(QThread):
    """Walks a folder tree off the UI thread so picking a huge or network
    folder never freezes the Browse click. Emits the running total as it
    goes, and reports partial results if cancelled."""

    progress = Signal(int)   # count so far
    counted = Signal(int)    # final count (only if not cancelled)

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self._folder = folder
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        count = 0
        for dirpath, dirnames, filenames in os.walk(self._folder):
            if self._cancelled:
                return
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS:
                    count += 1
            self.progress.emit(count)
        if not self._cancelled:
            self.counted.emit(count)


class SetupView(theme.ThemedWidget):
    scan_requested = Signal(str)       # source folder path
    resume_requested = Signal(str)     # source folder path
    settings_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._folder_path = ""
        self._build_ui()
        self.setAcceptDrops(True)

    def _build_ui(self):
        page = QVBoxLayout(self)
        page.addStretch(2)
        self._column = column = QWidget()
        column.setFixedWidth(_COLUMN_WIDTH)
        layout = QVBoxLayout(column)
        layout.setSpacing(10)
        page.addWidget(column, alignment=Qt.AlignHCenter)
        page.addStretch(3)

        layout.addWidget(self.label(theme.TITLE_PT + 6, bold=True, text="PhotoBrain"))
        promise = self.label(
            theme.HEADING_PT, soft=True,
            text="Finds the photos worth keeping in a big folder and sets the rest aside. "
                 "You check the result before anything moves.")
        promise.setWordWrap(True)
        layout.addWidget(promise)
        layout.addSpacing(14)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._path_edit = self.styled(QLineEdit(), theme.style_field)
        self._path_edit.setPlaceholderText("Choose a folder, or drop one here")
        self._path_edit.setAccessibleName("Photo folder")
        self._path_edit.editingFinished.connect(self._on_path_typed)
        row.addWidget(self._path_edit, 1)
        browse_btn = self.button("Choose folder…", theme.style_secondary)
        browse_btn.clicked.connect(self._on_browse)
        row.addWidget(browse_btn)
        layout.addLayout(row)
        self._count_label = self.label(soft=True)
        layout.addWidget(self._count_label)
        layout.addSpacing(6)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._scan_btn = self.button("Find my best photos", theme.style_primary)
        self._scan_btn.setEnabled(False)
        self._scan_btn.clicked.connect(self._on_scan)
        buttons.addWidget(self._scan_btn)
        self._resume_btn = self.button("Continue where I left off", theme.style_secondary,
                                       "Open the saved result for this folder without scanning again")
        self._resume_btn.setVisible(False)
        self._resume_btn.clicked.connect(self._on_resume)
        buttons.addWidget(self._resume_btn)
        buttons.addStretch(1)
        settings_btn = self.button("Settings", theme.style_link)
        settings_btn.clicked.connect(self.settings_requested.emit)
        buttons.addWidget(settings_btn)
        layout.addLayout(buttons)
        layout.addSpacing(26)

        # First-run guidance: what the app does and what it will create (UX-15).
        for title, text in (
            ("1. PhotoBrain looks at every photo",
             "Focus, light, faces, closed eyes and repeats. Everything stays on this PC."),
            ("2. You check its choices",
             "It opens on the closest decisions. Change any photo with one click."),
            ("3. Your photos are sorted",
             "Kept photos move to a folder named 03_KEEP and the rest to a folder of their own. "
             "Nothing is deleted, and one click puts everything back."),
        ):
            layout.addWidget(self.label(bold=True, text=title))
            detail = self.label(soft=True, text=text)
            detail.setWordWrap(True)
            layout.addWidget(detail)
        layout.addSpacing(16)
        note = self.label(
            theme.SMALL_PT, soft=True,
            text="PhotoBrain keeps its notes in a small .photobrain folder beside your photos.\n"
                 "Created by Nitin Vishwakarma (vishwakarma.nitin@gmail.com)")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.apply_styles()

    def apply_styles(self):
        super().apply_styles()
        # A centred column is given its one-line height; wrapped texts need more.
        self._column.ensurePolished()
        for widget in self._stylers:
            widget.ensurePolished()
        self._column.layout().invalidate()
        self._column.setMinimumHeight(self._column.layout().heightForWidth(_COLUMN_WIDTH))

    def _on_browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Select Photo Folder", "",
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if not folder:
            return
        self._set_folder(folder)

    def _on_path_typed(self):
        """Accept a folder the user typed or pasted into the path box."""
        text = self._path_edit.text().strip().strip('"')
        if text and text != self._folder_path:
            self._set_folder(text)

    def _set_folder(self, folder: str):
        """Single entry point for choosing a folder — from Browse, typing,
        or drag-and-drop. Validates, then counts off the UI thread."""
        folder = os.path.normpath(folder)
        self._path_edit.setText(folder)
        if not os.path.isdir(folder):
            self._folder_path = ""
            self._stop_count()
            self._count_label.setText("That folder doesn't exist.")
            self._scan_btn.setEnabled(False)
            self._resume_btn.setVisible(False)
            return

        self._folder_path = folder
        # Check for existing session (cheap, stays on the UI thread)
        self._resume_btn.setVisible(has_existing_session(folder))
        # Count files off the UI thread so a huge/network folder can't freeze
        # the app mid-click. Show immediate feedback while it runs.
        self._start_count(folder)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            if folder:
                self._set_folder(folder)
                event.acceptProposedAction()
                return

    def _start_count(self, folder: str):
        self._stop_count()
        self._count_label.setText("Counting photos…")
        self._scan_btn.setEnabled(False)
        worker = _FolderCountWorker(folder, self)
        worker.progress.connect(self._on_count_progress)
        worker.counted.connect(self._on_count_done)
        self._count_worker = worker
        worker.start()

    def _stop_count(self):
        worker = getattr(self, "_count_worker", None)
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(2000)
        self._count_worker = None

    def _on_count_progress(self, count: int):
        self._count_label.setText(f"Counting photos… {count:,} so far")

    def _on_count_done(self, count: int):
        self._count_label.setText(f"{count:,} photos found" if count else "No photos found in this folder.")
        self._scan_btn.setEnabled(count > 0)

    def refresh_session(self):
        """Offer to resume the chosen folder if it has saved progress by now."""
        self._resume_btn.setVisible(bool(self._folder_path) and has_existing_session(self._folder_path))

    def selected_folder(self) -> str:
        """The folder currently chosen on the home screen (may be empty)."""
        return self._folder_path

    def _on_scan(self):
        self._stop_count()
        if self._folder_path:
            self.scan_requested.emit(self._folder_path)

    def _on_resume(self):
        if self._folder_path:
            self.resume_requested.emit(self._folder_path)
