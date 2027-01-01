"""Setup/Home view — folder selection and scan trigger."""
import os
import shutil

from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QVBoxLayout, QWidget
from PySide6.QtCore import QStandardPaths, Signal, Qt, QThread, QTimer

from app.ui import theme
from app.ui.dialogs import ask
from app.util.cloud_files import download_size, size_text
from app.version import APP_VERSION
from app.util.paths import has_existing_session, SKIP_DIRS, SUPPORTED_EXTENSIONS, VIDEO_EXTENSIONS

_COLUMN_WIDTH = 600
_TYPING_PAUSE_MS = 500


def pictures_folder() -> str:
    return QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)


class _FolderCountWorker(QThread):
    """Walks a folder tree off the UI thread so picking a huge or network
    folder never freezes the Browse click. Emits the running total as it
    goes, and reports partial results if cancelled."""

    progress = Signal(int)   # count so far
    counted = Signal(int)    # final count (only if not cancelled)
    online_only = Signal(int, object)   # before `counted`: photos a scan would download, bytes
    videos = Signal(int, int, object)   # before `counted`: videos, those to download, their bytes

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self._folder = folder
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        found, online, size = [0, 0], [0, 0], [0, 0]    # photos, videos
        for dirpath, dirnames, filenames in os.walk(self._folder):
            if self._cancelled:
                return
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                ext = os.path.splitext(f)[1].lower()
                kind = 0 if ext in SUPPORTED_EXTENSIONS else 1 if ext in VIDEO_EXTENSIONS else None
                if kind is not None:
                    found[kind] += 1
                    to_download = download_size(os.path.join(dirpath, f))
                    if to_download is not None:
                        online[kind] += 1
                        size[kind] += to_download
            self.progress.emit(sum(found))
        if not self._cancelled:
            self.online_only.emit(online[0], size[0])
            self.videos.emit(found[1], online[1], size[1])
            self.counted.emit(found[0])


def _counted(photos: int, videos: int) -> str:
    """"1,200 photos and 56 videos", without the kind there is none of."""
    parts = [f"{n:,} {noun}{'' if n == 1 else 's'}" for n, noun in ((photos, "photo"), (videos, "video")) if n]
    return " and ".join(parts)


class SetupView(theme.ThemedWidget):
    scan_requested = Signal(str)       # source folder path
    resume_requested = Signal(str)     # source folder path
    settings_requested = Signal()
    with_videos_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._folder_path = ""
        self._forget_counts()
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
        # A pasted folder is taken without Enter: a grey button with no hint looked broken.
        self._typing_pause = QTimer(self)
        self._typing_pause.setSingleShot(True)
        self._typing_pause.setInterval(_TYPING_PAUSE_MS)
        self._typing_pause.timeout.connect(self._on_typing_paused)
        self._path_edit.textChanged.connect(lambda _text: self._typing_pause.start())
        row.addWidget(self._path_edit, 1)
        browse_btn = self.button("Choose folder…", theme.style_secondary)
        browse_btn.clicked.connect(self._on_browse)
        row.addWidget(browse_btn)
        layout.addLayout(row)
        self._count_label = self.label(soft=True)
        self._count_label.setWordWrap(True)
        layout.addWidget(self._count_label)
        self._videos_box = self.styled(QCheckBox("Sort the videos too"), theme.style_check)
        self._videos_box.setToolTip("Keeps your videos and sets aside copies, accidental ones and those that show nothing")
        self._videos_box.setChecked(True)
        self._videos_box.setVisible(False)
        self._videos_box.toggled.connect(self._on_with_videos)
        layout.addWidget(self._videos_box)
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
        self._again_label = self.label(
            theme.SMALL_PT, soft=True,
            text="“Find my best photos” looks only at what is new or changed since the last time, "
                 "and keeps what you decided.")
        self._again_label.setWordWrap(True)
        self._again_label.setVisible(False)
        layout.addWidget(self._again_label)
        layout.addSpacing(26)

        # First-run guidance: what the app does and what it will create (UX-15).
        for title, text in (
            ("1. PhotoBrain looks at every photo and video",
             "Focus, light, faces, closed eyes and repeats. Everything stays on this PC."),
            ("2. You check its choices",
             "Everything is decided already. Click only where it is wrong, then accept."),
            ("3. Your photos are sorted",
             "Kept photos move to a folder named 03_KEEP and the rest to 05_SET_ASIDE. "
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
                 f"Version {APP_VERSION}. "
                 "Created by Nitin Vishwakarma")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.apply_styles()

    def apply_styles(self):
        super().apply_styles()
        # A centred column is given its one-line height; wrapped texts need more.
        self._column.ensurePolished()
        for widget in self._stylers:
            widget.ensurePolished()
        self._fit_column()

    def _fit_column(self):
        self._column.layout().invalidate()
        self._column.setMinimumHeight(self._column.layout().heightForWidth(_COLUMN_WIDTH))

    def _on_browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Select Photo Folder", self._browse_from(),
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if not folder:
            return
        self._set_folder(folder)

    def _browse_from(self) -> str:
        """Where the folder window opens: the folder in the box, or else the pictures. Left
        to Windows it is the working folder, which is System32 for a Store app (UX-37)."""
        for folder in (self._folder_path, pictures_folder()):
            if folder and os.path.isdir(folder):
                return folder
        return os.path.expanduser("~")

    def _on_path_typed(self):
        """Accept a folder the user typed or pasted into the path box."""
        text = self._typed()
        # Compared as a path: the same folder in another spelling must not be counted again,
        # because that disables the start button under the very click that left this box (UX-40).
        if text and os.path.normpath(text) != self._folder_path:
            self._set_folder(text)

    def _typed(self) -> str:
        return self._path_edit.text().strip().strip('"')

    def _on_typing_paused(self):
        """Take a finished path; say nothing about one that may still be typed."""
        text = self._typed()
        folder = os.path.normpath(text) if text else ""
        if folder == self._folder_path:
            return
        # Not a whole drive on the way to a folder in it, and not a network
        # address, which can take seconds to answer: those wait for Enter.
        drive, rest = os.path.splitdrive(folder)
        if not drive or drive.startswith("\\\\") or not rest.strip("\\/") or not os.path.isdir(folder):
            return
        self._take_folder(folder)       # the text stays as it is: there may be more to come

    def offer_last_folder(self, folder: str):
        """Start with the folder worked on last, if it is still there. A network address
        is left alone: asking for it can take seconds."""
        if folder and not folder.startswith("\\\\") and has_existing_session(folder):
            self._set_folder(folder)

    def _set_folder(self, folder: str):
        """A folder that was chosen, dropped, or confirmed with Enter."""
        folder = os.path.normpath(folder)
        self._path_edit.setText(folder)
        self._take_folder(folder)

    def _take_folder(self, folder: str):
        """Single entry point for every folder: validates it, then counts off the UI thread."""
        if not os.path.isdir(folder):
            self._folder_path = ""
            self._stop_count()
            self._count_label.setText("That folder doesn't exist.")
            self._scan_btn.setEnabled(False)
            self._show_known(False)
            return

        self._folder_path = folder
        # Check for existing session (cheap, stays on the UI thread)
        self._show_known(has_existing_session(folder))
        # Count files off the UI thread so a huge/network folder can't freeze
        # the app mid-click. Show immediate feedback while it runs.
        self._start_count(folder)

    def _show_known(self, known: bool):
        """Whether PhotoBrain has looked through this folder before."""
        self._resume_btn.setVisible(known)
        self._again_label.setVisible(known)
        self._fit_column()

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
        self._forget_counts()
        self._videos_box.setVisible(False)
        self._count_label.setText("Counting…")
        self._scan_btn.setEnabled(False)
        worker = _FolderCountWorker(folder, self)
        worker.progress.connect(self._on_count_progress)
        worker.online_only.connect(self._on_online_only)
        worker.videos.connect(self._on_videos)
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
        self._count_label.setText(f"Counting… {count:,} so far")

    def _forget_counts(self):
        self._photos = 0
        self._online = (0, 0)           # photos a scan would download, and their size
        self._videos = (0, 0, 0)        # videos, those a scan would download, their size

    def _on_count_done(self, count: int):
        self._photos = count
        self._videos_box.setVisible(self._videos[0] > 0)
        self._show_counts()

    def _show_counts(self):
        videos = self._videos[0]
        sorted_too = videos if self.with_videos() else 0
        text = f"{_counted(self._photos, videos)} found" if self._photos or videos else (
            "No photos or videos found in this folder.")
        if videos > sorted_too:
            text += ". The videos will stay where they are"
        online, size = self._to_download()
        if online:
            text += (f". {online:,} of them ({size_text(size)}) are only online, in OneDrive for example, "
                     "and must be downloaded to be looked at.")
        self._count_label.setText(text)
        self._fit_column()      # the text may take a second line now
        self._scan_btn.setEnabled(self._photos + sorted_too > 0)

    def _on_online_only(self, online: int, size: int):
        self._online = (online, size)

    def _on_videos(self, videos: int, online: int, size: int):
        self._videos = (videos, online, size)

    def _to_download(self) -> tuple[int, int]:
        """How many files a scan would download, and their size."""
        online, size = self._online
        if self.with_videos():
            online, size = online + self._videos[1], size + self._videos[2]
        return online, size

    def with_videos(self) -> bool:
        return self._videos_box.isChecked()

    def set_with_videos(self, on: bool):
        self._videos_box.blockSignals(True)     # nothing was counted or chosen yet
        self._videos_box.setChecked(on)
        self._videos_box.blockSignals(False)

    def _on_with_videos(self, on: bool):
        self._show_counts()
        self.with_videos_changed.emit(on)

    def _may_download(self) -> bool:
        """Ask before a scan makes Windows download photos."""
        online, size = self._to_download()
        if not online:
            return True
        free = shutil.disk_usage(self._folder_path).free
        fits = size < free
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question if fits else QMessageBox.Warning)
        videos = self._videos[1] if self.with_videos() else 0
        box.setWindowTitle("Download them first?")
        box.setText(f"Windows will download {_counted(online - videos, videos)} ({size_text(size)}) to look at them.")
        box.setInformativeText(
            f"This drive has {size_text(free)} free. They stay on this PC afterwards; in File Explorer, "
            "\"Free up space\" makes them online-only again." if fits else
            f"This drive has only {size_text(free)} free, so they won't all fit. Choose a smaller folder.")
        go = box.addButton("Download and continue", QMessageBox.AcceptRole)
        stop = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(go if fits else stop)
        go.setEnabled(fits)
        ask(box)
        return box.clickedButton() is go

    def refresh_session(self):
        """Offer to resume the chosen folder if it has saved progress by now."""
        self._resume_btn.setVisible(bool(self._folder_path) and has_existing_session(self._folder_path))

    def selected_folder(self) -> str:
        """The folder currently chosen on the home screen (may be empty)."""
        return self._folder_path

    def _on_scan(self):
        self._stop_count()
        if self._folder_path and self._may_download():
            self.scan_requested.emit(self._folder_path)

    def _on_resume(self):
        if self._folder_path:
            self.resume_requested.emit(self._folder_path)
