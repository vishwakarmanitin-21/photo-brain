"""Scan progress: what is happening, how far along it is and how long is left."""
from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QProgressBar, QVBoxLayout

from app.core.pipeline import PHASE_FACES, PHASE_SHARE
from app.ui import theme

_STATS = [
    ("total_files", "Photos found"),
    ("duplicates", "Exact copies"),
    ("faces_detected", "Photos with people"),
    ("events", "Events"),
]

# Before this much is done, or this many seconds in, a guess would be wild.
_GUESS_AFTER_SHARE, _GUESS_AFTER_SECONDS = 0.05, 4


def time_left_text(elapsed: float, share_done: float) -> str:
    if share_done < _GUESS_AFTER_SHARE or elapsed < _GUESS_AFTER_SECONDS:
        return "Working out how long this takes…"
    left = elapsed * (1 - share_done) / share_done
    if left < 50:
        return "Less than a minute left"
    minutes = max(1, round(left / 60))
    if minutes < 60:
        return f"About {minutes} minute{'' if minutes == 1 else 's'} left"
    hours = left / 3600
    return f"About {hours:.1f} hours left"


class ScanView(theme.ThemedWidget):
    cancel_requested = Signal()
    continue_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._elapsed_seconds = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._build_ui()
        self.apply_styles()
        self.reset()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addStretch(2)
        self._title = self.label(theme.TITLE_PT, bold=True)
        self._phase_label = self.label(theme.HEADING_PT, soft=True)
        for label in (self._title, self._phase_label):
            label.setAlignment(Qt.AlignCenter)
            layout.addWidget(label)
        layout.addSpacing(10)

        self._progress = self.styled(QProgressBar(), theme.style_progress)
        self._progress.setRange(0, 100)
        self._progress.setTextVisible(False)
        self._progress.setFixedWidth(520)
        self._progress.setAccessibleName("Scan progress")
        layout.addWidget(self._progress, alignment=Qt.AlignCenter)

        self._time_label = self.label(soft=True)
        self._time_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._time_label)
        layout.addSpacing(18)

        stats = QGridLayout()
        stats.setHorizontalSpacing(36)
        stats.setVerticalSpacing(2)
        self._stat_labels = {}
        for column, (key, text) in enumerate(_STATS):
            value = self.label(theme.TITLE_PT, bold=True, text="0")
            name = self.label(theme.SMALL_PT, soft=True, text=text)
            for row, label in enumerate((value, name)):
                label.setAlignment(Qt.AlignCenter)
                stats.addWidget(label, row, column)
            self._stat_labels[key] = value
        centered = QHBoxLayout()
        centered.addStretch(1)
        centered.addLayout(stats)
        centered.addStretch(1)
        layout.addLayout(centered)
        layout.addSpacing(18)

        self._file_label = self.label(theme.SMALL_PT, soft=True)
        self._file_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._file_label)
        layout.addSpacing(8)

        self._cancel_btn = self.button("Stop for now", theme.style_secondary,
                                       "What was done so far is kept. The next scan goes on from there.")
        self._cancel_btn.clicked.connect(self.cancel_requested.emit)
        layout.addWidget(self._cancel_btn, alignment=Qt.AlignCenter)
        # Normally the final check opens by itself; this is the way on if it could not.
        self._continue_btn = self.button("Show the result", theme.style_primary)
        self._continue_btn.clicked.connect(self.continue_requested.emit)
        layout.addWidget(self._continue_btn, alignment=Qt.AlignCenter)
        layout.addStretch(3)

    def start_timer(self):
        self._elapsed_seconds = 0
        self._timer.start(1000)

    def stop_timer(self):
        self._timer.stop()

    def reset(self, with_faces: bool = True):
        self._phases = [p for p in PHASE_SHARE if with_faces or p != PHASE_FACES]
        self._phase_index = -1
        self._phase_fraction = 0.0
        self._elapsed_seconds = 0
        self._title.setText("Looking through your photos")
        self._phase_label.setText("Getting ready…")
        self._time_label.setText("Your photos are only read, never changed.")
        self._file_label.setText("")
        self._progress.setValue(0)
        for label in self._stat_labels.values():
            label.setText("0")
        self._cancel_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)
        self._cancel_btn.setText("Stop for now")
        self._continue_btn.setVisible(False)

    def show_cancelling(self):
        """Immediate feedback the moment the button is clicked, before the
        worker has finished winding down."""
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.setText("Stopping…")
        self._phase_label.setText("Stopping…")

    def show_completed(self):
        self._title.setText("All photos checked")
        self._phase_label.setText("Opening the result…")
        self._time_label.setText("")
        self._file_label.setText("")
        self._progress.setValue(100)
        self._cancel_btn.setVisible(False)
        self._continue_btn.setVisible(True)

    def share_done(self) -> float:
        """How much of the whole scan is done, by the time each step takes."""
        shares = [PHASE_SHARE[p] for p in self._phases]
        done = sum(shares[:max(0, self._phase_index)])
        if self._phase_index >= 0:
            done += shares[self._phase_index] * self._phase_fraction
        return done / sum(shares)

    @Slot(str, int, int)
    def update_progress(self, phase: str, current: int, total: int):
        self._phase_fraction = min(1.0, current / total) if total > 0 else 0.0
        self._progress.setValue(int(self.share_done() * 100))

    @Slot(str)
    def update_current_file(self, filename: str):
        self._file_label.setText(filename if len(filename) < 60 else "…" + filename[-57:])

    @Slot(str, int)
    def update_stats(self, stat_name: str, value: int):
        if stat_name in self._stat_labels:
            self._stat_labels[stat_name].setText(f"{value:,}")

    @Slot(str)
    def update_phase(self, phase: str):
        self._phase_index = self._phases.index(phase)
        self._phase_fraction = 0.0
        self._phase_label.setText(f"Step {self._phase_index + 1} of {len(self._phases)}: {phase}")
        theme.announce(self, self._phase_label.text())
        self._progress.setValue(int(self.share_done() * 100))

    def _tick(self):
        self._elapsed_seconds += 1
        self._time_label.setText(time_left_text(self._elapsed_seconds, self.share_done()))
