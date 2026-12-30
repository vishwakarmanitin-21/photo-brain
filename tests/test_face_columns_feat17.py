"""FEAT-17: everybody's face enlarged, the same person in the same column."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPointF, QSize, Qt, QThreadPool
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from app.core.face_columns import face_columns
from app.core.models import Face, Photo, Verdict
from app.ui.compare_dialog import CompareDialog
from app.ui.face_strip import around_face
from qt_photo_folder import photo_folder


def _face(x, y=0.3, size=0.1, **more) -> Face:
    fields = dict(main=True, sharpness=50.0, eyes_open=0.9, frontal=0.9)
    fields.update(more)
    return Face(x, y, size, size, **fields)


def _photo(pid, *faces, path=None) -> Photo:
    path = path or f"C:/x/{pid}.jpg"
    return Photo(id=pid, filepath=path, filename=f"{pid}.jpg", file_size=10, faces=tuple(faces), face_count=len(faces),
                 sharpness=100.0, brightness=120.0)


def _xs(columns, *ids):
    """Where each column's face is in each shot."""
    return [tuple(round(c.faces[i].x, 2) if i in c.faces else None for i in ids) for c in columns]


class ColumnTests(unittest.TestCase):
    def test_people_who_stay_put_share_a_column_from_left_to_right(self):
        a, b = _photo("a", _face(0.7), _face(0.1), _face(0.4)), _photo("b", _face(0.42), _face(0.12), _face(0.71))
        self.assertEqual([(0.1, 0.12), (0.4, 0.42), (0.7, 0.71)], _xs(face_columns([a, b], {}), "a", "b"))

    def test_the_whole_picture_may_have_moved(self):
        a = _photo("a", _face(0.1), _face(0.3), _face(0.5))
        b = _photo("b", _face(0.32), _face(0.52), _face(0.72))      # by more than from one person to the next
        self.assertEqual([(0.1, 0.32), (0.3, 0.52), (0.5, 0.72)], _xs(face_columns([a, b], {}), "a", "b"))

    def test_somebody_missing_leaves_a_gap(self):
        a, b = _photo("a", _face(0.1), _face(0.8)), _photo("b", _face(0.1), _face(0.45), _face(0.8))
        self.assertEqual([(0.1, 0.1), (None, 0.45), (0.8, 0.8)], _xs(face_columns([a, b], {}), "a", "b"))

    def test_names_win_over_places(self):
        a, b = _photo("a", _face(0.1), _face(0.4)), _photo("b", _face(0.1), _face(0.4))
        names = {"a": {a.faces[0]: "Mom", a.faces[1]: "Dad"}, "b": {b.faces[0]: "Dad", b.faces[1]: "Mom"}}
        columns = face_columns([a, b], names)
        self.assertEqual([("Mom", (0.1, 0.4)), ("Dad", (0.4, 0.1))], [(c.name, x) for c, x in zip(columns, _xs(columns, "a", "b"))])

    def test_a_name_known_in_one_shot_serves_both(self):
        a, b = _photo("a", _face(0.1), _face(0.6)), _photo("b", _face(0.11), _face(0.6))
        columns = face_columns([a, b], {"b": {b.faces[0]: "Mom"}})
        self.assertEqual(["Mom", ""], [c.name for c in columns])
        self.assertEqual([(0.1, 0.11), (0.6, 0.6)], _xs(columns, "a", "b"))

    def test_people_who_changed_places_are_told_apart_by_their_faces(self):
        a, b = _photo("a", _face(0.1), _face(0.2), _face(0.7)), _photo("b", _face(0.1), _face(0.2), _face(0.7))
        groups = {"a": {a.faces[0]: 1, a.faces[1]: 2}, "b": {b.faces[0]: 2, b.faces[1]: 1}}
        self.assertEqual([(0.1, 0.2), (0.2, 0.1), (0.7, 0.7)], _xs(face_columns([a, b], {}, groups), "a", "b"))

    def test_passers_by_are_left_out(self):
        a = _photo("a", _face(0.1), _face(0.5, main=False))
        self.assertEqual([(0.1,)], _xs(face_columns([a], {}), "a"))
        self.assertEqual([], face_columns([_photo("n")], {}))
        self.assertEqual([], face_columns([], {}))

    def test_a_much_larger_face_is_somebody_else(self):
        a, b = _photo("a", _face(0.3, size=0.05)), _photo("b", _face(0.3, size=0.2))
        self.assertEqual(2, len(face_columns([a, b], {})))


class StripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _wait(self):
        QThreadPool.globalInstance().waitForDone(5000)
        for _ in range(5):
            self.app.processEvents()

    def test_cut_outs_stay_inside_the_picture(self):
        for face in (_face(0.0, 0.0), _face(0.95, 0.95), _face(0.4, 0.4, 0.9)):
            area = around_face(face, QSize(400, 300))
            self.assertTrue(0 <= area.left() and 0 <= area.top() and area.right() < 400 and area.bottom() < 300, area)

    def test_faces_problems_and_a_click_that_zooms_both(self):
        with photo_folder() as folder:
            photos = []
            for pid, eyes in (("a", 0.9), ("b", 0.1)):
                path = os.path.join(folder, f"{pid}.jpg")
                Image.new("RGB", (900, 600), (200, 40, 40) if pid == "a" else (40, 40, 200)).save(path)
                photos.append(_photo(pid, _face(0.6, eyes_open=eyes), path=path))
            dialog = CompareDialog(photos, image_px=200)
            self.addCleanup(dialog.deleteLater)
            dialog._strip_check.setChecked(True)
            dialog.show()
            self._wait()
            tiles = [dialog._strip._tiles[i][0] for i in "ab"]
            self.assertEqual([None, "eyes closed or down"], [t._problem for t in tiles])
            red, blue = (t._picture.toImage().pixelColor(20, 20) for t in tiles)
            self.assertTrue(red.red() > 150 and blue.blue() > 150)      # each from its own photo
            QTest.mouseClick(tiles[0], Qt.LeftButton)
            for panel in dialog._panels:
                self.assertFalse(panel.view.is_fit())
                x, y = panel.view._photo_point(QPointF(panel.view.width() / 2, panel.view.height() / 2))
                self.assertAlmostEqual(0.65, x, 1)
                self.assertAlmostEqual(0.35, y, 1)
            dialog._strip_check.setChecked(False)
            self.assertFalse(dialog._strip.isVisible())
            dialog.close()

    def test_best_marks_the_shot_that_is_kept(self):
        with photo_folder() as folder:
            photos = []
            for pid, score, verdict in (("a", 0.5, Verdict.KEEP), ("b", 0.9, Verdict.ARCHIVE)):
                path = os.path.join(folder, f"{pid}.jpg")
                Image.new("RGB", (90, 60)).save(path)
                photos.append(_photo(pid, path=path))
                photos[-1].quality_score, photos[-1].verdict = score, verdict
            dialog = CompareDialog(photos, image_px=100)
            self.addCleanup(dialog.deleteLater)
            marked = [label.text() for label in dialog.findChildren(QLabel) if "Best" in label.text()]
            self.assertEqual(1, len(marked))
            self.assertIn("a.jpg", marked[0])
            self._wait()

    def test_no_strip_without_faces(self):
        with photo_folder() as folder:
            path = os.path.join(folder, "a.jpg")
            Image.new("RGB", (90, 60)).save(path)
            dialog = CompareDialog([_photo("a", path=path), _photo("b", path=path)], image_px=100)
            self.addCleanup(dialog.deleteLater)
            dialog.show()
            self.assertFalse(dialog._strip.isVisible())
            self.assertFalse(dialog._strip_check.isVisible())
            self._wait()
            dialog.close()


if __name__ == "__main__":
    unittest.main()
