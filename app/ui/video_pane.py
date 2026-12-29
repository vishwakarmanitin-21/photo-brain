"""Plays a video inside the full-size view (FEAT-13), with sound and a position bar."""
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from app.core.video import length_text
from app.ui import theme


class VideoPane(QWidget):
    failed = Signal()       # this video can't be played here

    def __init__(self, parent=None):
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        self._sound = QAudioOutput(self)
        self._player.setAudioOutput(self._sound)
        self._screen = QVideoWidget()
        self._player.setVideoOutput(self._screen)
        self._pause_btn = QPushButton("Pause")
        theme.style_secondary(self._pause_btn)
        self._pause_btn.clicked.connect(self.toggle)
        self._bar = QSlider(Qt.Horizontal)
        self._bar.setAccessibleName("Position in the video")
        self._time = QLabel()
        for widget in (self._screen, self._pause_btn, self._bar):
            widget.setFocusPolicy(Qt.NoFocus)       # the keys belong to the viewer

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._screen, 1)
        row = QHBoxLayout()
        row.addWidget(self._pause_btn)
        row.addWidget(self._bar, 1)
        row.addWidget(self._time)
        layout.addLayout(row)

        self._player.durationChanged.connect(lambda length: self._bar.setRange(0, length))
        self._player.positionChanged.connect(self._on_position)
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.errorOccurred.connect(lambda *_: self.failed.emit())
        self._bar.sliderMoved.connect(self._player.setPosition)

    def play(self, path: str) -> None:
        self._player.setSource(QUrl.fromLocalFile(path))
        self._player.play()

    def toggle(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def skip(self, milliseconds: int) -> None:
        self._player.setPosition(max(0, min(self._player.duration(), self._player.position() + milliseconds)))

    def close_file(self) -> None:
        """Stop and let go of the file: Windows can't move one that is open."""
        self._player.stop()
        self._player.setSource(QUrl())

    def _on_position(self, position: int) -> None:
        if not self._bar.isSliderDown():
            self._bar.setValue(position)
        self._time.setText(f"{length_text(position // 1000)} of {length_text(self._player.duration() / 1000)}")

    def _on_state(self, state) -> None:
        self._pause_btn.setText("Pause" if state == QMediaPlayer.PlayingState else "Play")
