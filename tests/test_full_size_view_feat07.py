"""FEAT-07: full-size viewer (fit / 100% / zoom / pan, ←/→, K/A, Ctrl+Z),
the shared zoom-pan panel and Compare's linked zoom."""
import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.models import Photo, Verdict
from app.ui.compare_dialog import CompareDialog
from app.ui.photo_viewer import PhotoViewer
from app.ui.zoom_pan_view import ZoomPanView
from qt_photo_folder import photo_folder


def _app():
    return QApplication.instance() or QApplication([])


def _wait(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end and not cond():
        QApplication.processEvents()
        time.sleep(0.02)
    return cond()


def _image(w, h, color=(30, 120, 200)):
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(*color))
    return img


def _jpeg(folder, name, w=1600, h=1200, color=(90, 120, 150)):
    path = os.path.join(folder, name)
    Image.new("RGB", (w, h), color).save(path, quality=90)
    return path


def _photo(path, pid, cid="c1", score=0.5):
    return Photo(id=pid, filepath=path, filename=os.path.basename(path), file_size=1,
                 sharpness=100.0, brightness=120.0, quality_score=score,
                 verdict=Verdict.REVIEW, cluster_id=cid)


class ZoomPanViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _view(self, natural=QSize(4000, 3000), loaded=(1000, 750)):
        v = ZoomPanView()
        self.addCleanup(v.deleteLater)
        v.resize(800, 600)
        v.set_image(_image(*loaded), natural)
        return v

    def test_starts_at_fit_and_goes_to_100_percent(self):
        v = self._view()
        self.assertTrue(v.is_fit())
        self.assertEqual(20, v.zoom_percent())           # 4000 px into 800 px
        v.actual_size()
        self.assertEqual(100, v.zoom_percent())
        v.toggle_fit_actual()
        self.assertTrue(v.is_fit())

    def test_zoom_keeps_the_point_under_the_cursor(self):
        v = self._view()
        anchor = QPointF(600, 150)
        before = v._photo_point(anchor)
        v.zoom_by(3.0, anchor)
        after = v._photo_point(anchor)
        self.assertAlmostEqual(before[0], after[0], places=3)
        self.assertAlmostEqual(before[1], after[1], places=3)

    def test_pan_is_clamped_to_the_photo(self):
        v = self._view()
        v.actual_size()
        v._cx, v._cy = 5.0, -5.0
        v._clamp_centre()
        rect = v._target_rect()
        self.assertLessEqual(rect.left(), 0)
        self.assertGreaterEqual(rect.right(), v.width())
        self.assertLessEqual(rect.top(), 0)

    def test_swapping_in_full_resolution_keeps_the_view(self):
        v = self._view()
        v.zoom_by(4.0, QPointF(200, 200))
        state = (v.zoom(), v._cx, v._cy)
        v.set_image(_image(4000, 3000), QSize(4000, 3000), keep_view=True)
        self.assertEqual(state, (v.zoom(), v._cx, v._cy))
        self.assertTrue(v.loaded_is_full_resolution())

    def test_asks_for_full_resolution_only_when_needed(self):
        v = self._view()
        asked = []
        v.wants_full_resolution.connect(lambda: asked.append(True))
        v.zoom_by(1.1)                       # 22% of 4000 px: the 1000-px copy still suffices
        self.assertEqual([], asked)
        v.actual_size()                      # 100% needs the real pixels
        self.assertEqual([True], asked)
        v.zoom_by(2.0)
        self.assertEqual([True], asked)      # once

    def test_user_changes_announce_programmatic_ones_do_not(self):
        v = self._view()
        seen = []
        v.view_changed.connect(lambda *a: seen.append(a))
        v.set_view(3.0, 0.3, 0.4)
        self.assertEqual([], seen)
        v.zoom_by(2.0)
        self.assertEqual(1, len(seen))

    def test_small_photo_is_never_enlarged_to_fit(self):
        v = self._view(natural=QSize(400, 300), loaded=(400, 300))   # smaller than the 800x600 panel
        self.assertEqual(100, v.zoom_percent())
        self.assertTrue(v.is_fit())
        v.zoom_by(0.5)                                           # cannot shrink below true size either
        self.assertEqual(100, v.zoom_percent())

    def test_wheel_zooms(self):
        v = self._view()
        ev = QWheelEvent(QPointF(400, 300), QPointF(400, 300), QPoint(0, 0), QPoint(0, 120),
                         Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        v.wheelEvent(ev)
        self.assertGreater(v.zoom_percent(), 20)


class PhotoViewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_navigate_decide_undo_and_zoom(self):
        with photo_folder() as d:
            photos = [_photo(_jpeg(d, f"{i}.jpg", color=(40 * i, 90, 90)), f"p{i}") for i in range(3)]
            decided, undone = [], []
            viewer = PhotoViewer(photos, 1, on_verdict=lambda p, v: decided.append((p.id, v)),
                                 on_undo=lambda: undone.append(True))
            self.addCleanup(viewer.deleteLater)
            viewer.resize(1000, 700)
            self.assertTrue(_wait(viewer._view.has_image))
            self.assertIn("2 of 3", viewer._title.text())
            QTest.keyClick(viewer, Qt.Key_Right)
            self.assertEqual("p2", viewer.current_photo().id)
            QTest.keyClick(viewer, Qt.Key_Right)                 # stops at the end
            self.assertEqual("p2", viewer.current_photo().id)
            QTest.keyClick(viewer, Qt.Key_K)
            for key in (Qt.Key_D, Qt.Key_Delete, Qt.Key_R):      # nothing is deleted from here
                QTest.keyClick(viewer, key)
            self.assertEqual([("p2", Verdict.KEEP)], decided)
            QTest.keyClick(viewer, Qt.Key_Z, Qt.ControlModifier)
            self.assertEqual([True], undone)
            self.assertTrue(_wait(viewer._view.has_image))
            QTest.keyClick(viewer, Qt.Key_Space)                 # fit -> 100%
            self.assertEqual(100, viewer._view.zoom_percent())
            # 100% of a 1600-px photo needs the full decode, swapped in place
            self.assertTrue(_wait(viewer._view.loaded_is_full_resolution))
            self.assertEqual(100, viewer._view.zoom_percent())
            QTest.keyClick(viewer, Qt.Key_Left)
            self.assertEqual("p1", viewer.current_photo().id)


class CompareLinkedZoomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def test_zooming_one_photo_zooms_the_others_and_fetches_full_size(self):
        with photo_folder() as d:
            photos = [_photo(_jpeg(d, f"{i}.jpg"), f"p{i}") for i in range(3)]
            dlg = CompareDialog(photos, image_px=300)
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(_wait(lambda: all(p.view.has_image() for p in dlg._panels)))
            first, others = dlg._panels[0].view, [p.view for p in dlg._panels[1:]]
            first.zoom_by(3.0, QPointF(250, 80))
            for v in others:
                self.assertAlmostEqual(first.zoom() / first.fit_zoom(), v.zoom() / v.fit_zoom(), places=3)
                self.assertAlmostEqual(first._cx, v._cx, places=3)
            self.assertTrue(_wait(lambda: all(p.view.loaded_is_full_resolution() for p in dlg._panels)))

    def test_close_button_is_present(self):
        from PySide6.QtWidgets import QDialogButtonBox
        with photo_folder() as d:
            dlg = CompareDialog([_photo(_jpeg(d, "a.jpg"), "a"), _photo(_jpeg(d, "b.jpg"), "b")], image_px=200)
            self.addCleanup(dlg.deleteLater)
            boxes = dlg.findChildren(QDialogButtonBox)
            self.assertEqual(1, len(boxes))
            self.assertIsNotNone(boxes[0].button(QDialogButtonBox.Close))


if __name__ == "__main__":
    unittest.main()
