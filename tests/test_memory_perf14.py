"""PERF-14: a window that was closed is gone, with every picture it showed."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from app.core.auto_shortlist import Amount
from app.core.models import Photo
from app.ui.compare_dialog import CompareDialog
from app.ui.dialogs import ask
from app.ui.final_check_view import FinalCheckView
from app.ui.photo_viewer import PhotoViewer
from tests.test_final_check import _clusters, _library


class ClosedWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _in_a_running_app(self, work):
        """Calls `work` as a click would: from inside the event loop."""
        loop = QEventLoop()
        QTimer.singleShot(0, lambda: (work(), QTimer.singleShot(0, loop.quit)))
        QTimer.singleShot(20000, loop.quit)
        loop.exec()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_the_large_view_and_compare_are_gone_after_closing(self):
        photos = _library()
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.load(photos, _clusters(photos), Amount.BALANCED, False)
        shown = []

        def look(window):
            shown.append(window)
            window.show()
            window.close()
            return 0

        with patch.object(PhotoViewer, "exec", look), patch.object(CompareDialog, "exec", look):
            self._in_a_running_app(lambda: (view._open_viewer("best"), view._compare(["best", "close"])))
        self.assertEqual([PhotoViewer, CompareDialog], [type(window) for window in shown])
        self.assertEqual([], view.findChildren(QDialog))

    def test_pictures_go_at_once_and_late_ones_are_not_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            photos = []
            for name in "ab":
                path = os.path.join(folder, name + ".jpg")
                Image.new("RGB", (400, 300), (90, 120, 150)).save(path)
                photos.append(Photo(id=name, filepath=path, filename=name + ".jpg", file_size=1))
            for window in (PhotoViewer(photos), CompareDialog(photos)):
                self.addCleanup(window.deleteLater)
                views = [window._view] if isinstance(window, PhotoViewer) else [p.view for p in window._panels]
                self._wait_for(lambda: all(v.has_image() for v in views))
                late = views[0]._pixmap.toImage()
                window.close()
                window.done(0)      # twice does no harm
                self.assertFalse(any(v.has_image() for v in views))
                window._on_loaded("a", "screen" if isinstance(window, PhotoViewer) else False, late)
                self.assertFalse(any(v.has_image() for v in views))
                if isinstance(window, PhotoViewer):
                    self.assertFalse(window._screen_images)

    def _wait_for(self, done):
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: done() and loop.quit())
        timer.start(10)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        self.assertTrue(done())

    def test_what_was_chosen_can_be_read_after_asking(self):
        class Question(QDialog):
            def exec(self):
                self.answer = "yes"
                return QDialog.Accepted

        read = []

        def work():
            question = Question()
            self.assertEqual(QDialog.Accepted, ask(question))
            QApplication.processEvents()
            read.append((question.answer, question.windowTitle()))

        self._in_a_running_app(work)
        self.assertEqual([("yes", "")], read)

    def test_every_window_is_shown_through_ask(self):
        for file in Path("app/ui").glob("*.py"):
            shows = file.read_text(encoding="utf-8").count(".exec()")
            self.assertEqual(1 if file.name == "dialogs.py" else 0, shows, file.name)


class ReservedMemoryTests(unittest.TestCase):
    def test_the_maths_uses_one_core(self):
        """Every core more reserves 32 MB, twice."""
        env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
        out = subprocess.run([sys.executable, "-c", "import app.main, os; print(os.environ['OPENBLAS_NUM_THREADS'])"],
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual("1", out.stdout.strip(), out.stderr)


if __name__ == "__main__":
    unittest.main()
