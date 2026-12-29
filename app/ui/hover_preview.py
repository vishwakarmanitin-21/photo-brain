"""The large picture beside the mouse while Alt is held over a photo.

The small picture of the photo is shown at once and the sharp one replaces it when
it has been read in the background, so moving over many photos never waits.
"""
import math
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QCursor, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

from app.core.models import Photo
from app.ui.image_loading import load_bounded_image

PREVIEW_SIZE = 800      # points
PREVIEW_MAX = 2400      # pixels (800 points at up to 300% scaling)
_KEPT = 8               # sharp pictures, about 10 MB each
_LOADERS = 2
_ALT_PAUSE_MS = 150     # so that Alt+Tab doesn't flash a picture
_FROM_MOUSE = 20


class _Loaded(QObject):
    done = Signal(str, int, QImage)


class _Load(QRunnable):
    def __init__(self, photo: Photo, pixels: int, relay: _Loaded):
        super().__init__()
        self._photo, self._pixels, self._relay = photo, pixels, relay

    def run(self):
        image = load_bounded_image(self._photo.filepath, self._pixels, self._photo.picture_at)
        try:
            self._relay.done.emit(self._photo.id, self._pixels, image)
        except RuntimeError:
            pass    # the window is gone


class HoverPreview(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        frame = QFrame(self)
        frame.setObjectName("frame")
        frame.setStyleSheet("#frame { background: palette(window); border: 1px solid palette(mid); }")
        self._picture = QLabel()
        self._picture.setAlignment(Qt.AlignCenter)
        inside = QVBoxLayout(frame)
        inside.setContentsMargins(3, 3, 3, 3)
        inside.addWidget(self._picture)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(frame)

        self._photo: Optional[Photo] = None     # the one under the mouse
        self._small = QPixmap()
        self._showing = False
        self._sharp: OrderedDict[tuple[str, int], QImage] = OrderedDict()
        self._loading: set[tuple[str, int]] = set()
        self._relay = _Loaded()
        self._relay.done.connect(self._on_loaded)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)
        self._order = 0
        self._alt_pause = QTimer(self)
        self._alt_pause.setSingleShot(True)
        self._alt_pause.setInterval(_ALT_PAUSE_MS)
        self._alt_pause.timeout.connect(self._show)
        self._watched = None
        self.hide()

    def mouse_over(self, photo: Photo, small: QPixmap) -> None:
        """The mouse is on this photo; `small`: its picture as far as it is there already."""
        self.mouse_gone()
        self._photo, self._small = photo, small
        self._watch(self.parentWidget().window().windowHandle())
        if QApplication.keyboardModifiers() & Qt.AltModifier:
            self._show()

    def mouse_gone(self) -> None:
        self._photo = None
        self._stop_showing()
        self._watch(None)

    def _watch(self, window) -> None:
        """Listen for Alt in the window, but only while the mouse is on a photo."""
        if self._watched is not None:
            self._watched.removeEventFilter(self)
        self._watched = window
        if window is not None:
            window.installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.KeyPress and event.key() == Qt.Key_Alt:
            if self._photo is not None and not self._showing and not event.isAutoRepeat():
                self._alt_pause.start()
        elif kind == QEvent.FocusOut or (kind == QEvent.KeyRelease and event.key() == Qt.Key_Alt
                                         and not event.isAutoRepeat()):
            self._stop_showing()
        return False

    def _stop_showing(self) -> None:
        self._alt_pause.stop()
        self._showing = False
        self.hide()

    def _show(self) -> None:
        photo = self._photo
        if photo is None:
            return
        self._showing = True
        key = (photo.id, self._pixels())
        sharp = self._sharp.get(key)
        if sharp is not None:
            self._sharp.move_to_end(key)
            self._draw(QPixmap.fromImage(sharp))
            return
        self._draw(self._small)
        if key not in self._loading:
            self._loading.add(key)
            self._order += 1    # the photo under the mouse goes before those passed on the way
            self._pool.start(_Load(photo, key[1], self._relay), self._order)

    def _on_loaded(self, photo_id: str, pixels: int, image: QImage) -> None:
        key = (photo_id, pixels)
        self._loading.discard(key)
        if image.isNull():
            return
        self._sharp[key] = image
        while len(self._sharp) > _KEPT:
            self._sharp.popitem(last=False)
        if self._showing and self._photo is not None and key == (self._photo.id, self._pixels()):
            self._draw(QPixmap.fromImage(image))

    def _screen(self):
        return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()

    def _pixels(self) -> int:
        return min(PREVIEW_MAX, math.ceil(PREVIEW_SIZE * max(1.0, self._screen().devicePixelRatio())))

    def _draw(self, picture: QPixmap) -> None:
        """Show the picture beside the mouse, inside the screen the mouse is on."""
        if picture.isNull():
            return
        screen, mouse, pixels = self._screen(), QCursor.pos(), self._pixels()
        scaled = picture.scaled(pixels, pixels, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(max(1.0, screen.devicePixelRatio()))
        self._picture.setPixmap(scaled)
        self.adjustSize()
        area = screen.availableGeometry()
        corner = mouse + QPoint(_FROM_MOUSE, _FROM_MOUSE)
        if corner.x() + self.width() > area.right():
            corner.setX(mouse.x() - self.width() - _FROM_MOUSE)
        if corner.y() + self.height() > area.bottom():
            corner.setY(mouse.y() - self.height() - _FROM_MOUSE)
        self.move(max(area.left(), corner.x()), max(area.top(), corner.y()))
        self.show()
        self.raise_()
