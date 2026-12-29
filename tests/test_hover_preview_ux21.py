"""UX-21: the large picture beside the mouse appears at once and never holds the app up."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent, QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from app.core.models import Cluster, Photo
from app.ui import hover_preview
from app.ui.hover_preview import HoverPreview
from app.ui.review_view import ReviewView

RED, BLUE = (200, 0, 0), (0, 0, 200)


class HoverPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.photos = []
        for name, color in (("a", RED), ("b", BLUE)):
            path = os.path.join(temp.name, name + ".jpg")
            Image.new("RGB", (1200, 900), color).save(path)
            self.photos.append(Photo(id=name, filepath=path, filename=name + ".jpg", file_size=1))
        self.window = QWidget()
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.preview = HoverPreview(self.window)
        self.addCleanup(self._settle)
        self.addCleanup(self.preview.mouse_gone)
        self.small = QPixmap(40, 30)
        self.small.fill(Qt.green)

    def _settle(self):
        self.preview._pool.waitForDone()
        self.app.processEvents()

    def _alt(self, held=True):
        patcher = patch.object(QApplication, "keyboardModifiers",
                               return_value=Qt.AltModifier if held else Qt.NoModifier)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _send(self, event):
        QApplication.sendEvent(self.window.windowHandle(), event)

    def _key(self, kind):
        self._send(QKeyEvent(kind, Qt.Key_Alt, Qt.NoModifier))

    def _color(self):
        color = self.preview._picture.pixmap().toImage().pixelColor(100, 100)
        return max(("red", color.red()), ("green", color.green()), ("blue", color.blue()), key=lambda c: c[1])[0]

    def test_small_picture_at_once_then_the_sharp_one(self):
        self._alt()
        hold = threading.Event()
        load = hover_preview.load_bounded_image
        with patch.object(hover_preview, "load_bounded_image", side_effect=lambda *a: hold.wait(5) and load(*a)):
            start = time.perf_counter()
            self.preview.mouse_over(self.photos[0], self.small)
            self.assertLess(time.perf_counter() - start, 1)     # the photo itself is still being read
            self.assertTrue(self.preview.isVisible())
            self.assertEqual("green", self._color())
            size = self.preview.size()
            hold.set()
            self._settle()
        self.assertEqual("red", self._color())
        self.assertEqual(size, self.preview.size())             # it doesn't jump

    def test_a_photo_already_seen_is_not_read_again(self):
        self._alt()
        self.preview.mouse_over(self.photos[0], self.small)
        self._settle()
        with patch.object(hover_preview, "load_bounded_image") as load:
            self.preview.mouse_gone()
            self.assertFalse(self.preview.isVisible())
            self.preview.mouse_over(self.photos[0], self.small)
        load.assert_not_called()
        self.assertEqual("red", self._color())

    def test_a_late_picture_never_replaces_the_next_photo(self):
        self._alt()
        self.preview.mouse_over(self.photos[0], self.small)
        self.preview.mouse_over(self.photos[1], self.small)
        self._settle()
        self.assertEqual("blue", self._color())
        self.preview.mouse_gone()
        self.preview._on_loaded("b", self.preview._pixels(), self.small.toImage())
        self.assertFalse(self.preview.isVisible())

    def test_alt_pressed_when_the_mouse_is_already_there(self):
        self._alt(held=False)
        self.preview.mouse_over(self.photos[0], self.small)
        self.assertFalse(self.preview.isVisible())
        self._key(QEvent.KeyPress)
        self.assertTrue(self.preview._alt_pause.isActive())
        self.preview._alt_pause.timeout.emit()
        self.assertTrue(self.preview.isVisible())
        self._key(QEvent.KeyRelease)
        self.assertFalse(self.preview.isVisible())

    def test_switching_to_another_window_closes_it(self):
        self._alt(held=False)
        self.preview.mouse_over(self.photos[0], self.small)
        self._key(QEvent.KeyPress)
        self._send(QFocusEvent(QEvent.FocusOut))
        self.assertFalse(self.preview._alt_pause.isActive())
        self.preview._show()
        self._send(QFocusEvent(QEvent.FocusOut))
        self.assertFalse(self.preview.isVisible())

    def test_the_mouse_away_from_photos_alt_does_nothing(self):
        self._alt(held=False)
        self.preview.mouse_over(self.photos[0], self.small)
        self.preview.mouse_gone()
        self._key(QEvent.KeyPress)
        self.assertFalse(self.preview._alt_pause.isActive())

    def test_the_review_screen_uses_it(self):
        view = ReviewView()
        self.addCleanup(view.deleteLater)
        for photo in self.photos:
            photo.cluster_id = "c"
        view.load_data([Cluster(id="c", label="x", member_count=2)], {"c": self.photos}, has_undo=False, events=[])
        view.resize(1200, 800)
        view.show()
        self.app.processEvents()
        tile = view._thumb_widgets["a"]
        with patch.object(view._hover_preview, "mouse_over") as over:
            tile.hovered.emit("a")
        self.assertEqual("a", over.call_args.args[0].id)


if __name__ == "__main__":
    unittest.main()
