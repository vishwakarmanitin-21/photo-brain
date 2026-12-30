"""Loads photos sharp in exactly the size they are shown, off the UI thread.

The saved small pictures are 320 pixels wide; anything shown larger comes from the
photo itself. Only what is on screen is loaded, and never a file that Windows would
have to download first: the small picture stays then.
"""
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap

from app.core.models import Face, Photo
from app.ui.face_strip import around_face
from app.ui.image_loading import load_bounded_image
from app.util.cloud_files import download_size

_LOOK_PX = 2400         # enough of the photo for its faces to be cut out sharply
_LOADERS = 6
_KEPT = 160             # pictures held ready, about 100 MB


@dataclass
class Close:
    """A shot in the size it is shown, and its faces."""
    picture: QPixmap
    faces: list[QPixmap]


class _Relay(QObject):
    done = Signal(str, QImage, list)


class _CloseTask(QRunnable):
    def __init__(self, photo: Photo, faces: list[Face], shot_px: QSize, face_px: int, loader: "CloseLoader"):
        super().__init__()
        self.photo, self.faces, self.shot_px, self.face_px, self.loader = photo, faces, shot_px, face_px, loader

    def run(self):
        picture, cuts = QImage(), []
        # Scrolled past by now, or a file Windows would have to download first.
        if self.photo.id in self.loader.wanted and download_size(self.photo.filepath) is None:
            image = load_bounded_image(self.photo.filepath, self.loader.look_px if self.faces else max(self.shot_px.width(), self.shot_px.height()), self.photo.picture_at)
            if not image.isNull():
                picture = image.scaled(self.shot_px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                cuts = [image.copy(around_face(face, image.size())).scaled(
                    self.face_px, self.face_px, Qt.KeepAspectRatio, Qt.SmoothTransformation) for face in self.faces]
        try:
            self.loader.relay.done.emit(self.photo.id, picture, cuts)
        except RuntimeError:
            pass    # the screen is gone


class CloseLoader(QObject):
    """Loads shots from the photos themselves, those on screen first."""

    ready = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.wanted: frozenset[str] = frozenset()       # on screen now; read by the loading threads
        self.look_px, self._kept = _LOOK_PX, _KEPT
        self.relay = _Relay()
        self.relay.done.connect(self._on_done)
        self._ready: OrderedDict[str, Close] = OrderedDict()
        self._waiting: set[str] = set()
        self._order = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)

    def get(self, photo: Photo) -> Optional[Close]:
        close = self._ready.get(photo.id)
        if close is not None:
            self._ready.move_to_end(photo.id)
        return close

    def ask(self, photo: Photo, faces: list[Face], shot_px: QSize, face_px: int) -> None:
        if photo.id in self._ready or photo.id in self._waiting:
            return
        self._waiting.add(photo.id)
        self._order += 1
        self._pool.start(_CloseTask(photo, faces, shot_px, face_px, self), self._order)

    def set_zoom(self, zoom: float) -> None:
        """Larger pictures: more of each photo is needed, and fewer of them fit in memory."""
        self.look_px = round(_LOOK_PX * max(1.0, zoom))
        self._kept = max(40, round(_KEPT / max(1.0, zoom) ** 2))

    def clear(self) -> None:
        self._pool.clear()
        self._waiting.clear()
        self._ready.clear()

    def wait(self) -> None:
        self._pool.waitForDone(20000)

    def _on_done(self, photo_id: str, picture: QImage, cuts: list[QImage]) -> None:
        self._waiting.discard(photo_id)
        if picture.isNull():
            return      # the small picture stays
        self._ready[photo_id] = Close(QPixmap.fromImage(picture), [QPixmap.fromImage(cut) for cut in cuts])
        while len(self._ready) > self._kept:
            self._ready.popitem(last=False)
        self.ready.emit(photo_id)
