"""Background worker for high-resolution review previews."""
import logging
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from app.core.models import Photo
from app.core.thumbnails import PreviewCache

log = logging.getLogger("photobrain.preview_worker")

_AT_ONCE = 4     # photos decoded side by side; each can take 100 MB for a moment


class PreviewWorker(QThread):
    preview_ready = Signal(str, int, object)  # photo_id, display_size, QImage
    all_finished = Signal()

    def __init__(
        self,
        photos: list[Photo],
        display_size: int,
        preview_cache: PreviewCache,
    ):
        super().__init__()
        self.photos = photos
        self.display_size = display_size
        self.preview_cache = preview_cache
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        # In the order asked for, so the photos on screen come first.
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            list(pool.map(self._prepare, self.photos))

        if not self._cancelled:
            self.all_finished.emit()

    def _prepare(self, photo: Photo):
        if self._cancelled:
            return
        path = self.preview_cache.generate_preview(photo, self.display_size)
        if not path or self._cancelled:
            return
        image = QImage(path)
        if not image.isNull():
            self.preview_ready.emit(photo.id, self.display_size, image)
