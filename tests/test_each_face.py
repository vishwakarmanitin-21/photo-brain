"""Each face is recorded on its own, survives a save, and can be shown over the photo."""
import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Suggestion, explain, find_face_problem, find_fault
from app.core.faces import FaceBox
from app.core.models import Face, Photo, Verdict
from app.core.session_store import SCHEMA_VERSION, SessionStore
from app.core.sharpness import average_face_sharpness
from app.ui.compare_dialog import CompareDialog
from app.ui.face_marks import face_marks
from app.ui.photo_viewer import PhotoViewer

GOOD = Face(0.1, 0.2, 0.3, 0.4, main=True, sharpness=120.0, eyes_open=0.9, smile=0.5, frontal=0.8)
BLINK = Face(0.5, 0.2, 0.2, 0.3, main=True, sharpness=120.0, eyes_open=0.05, smile=0.0, frontal=0.8)
PASSER_BY = Face(0.9, 0.9, 0.02, 0.02)


def _photo(pid="p", faces=(GOOD, BLINK, PASSER_BY)) -> Photo:
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1,
                 cluster_id="c", quality_score=0.6, face_count=len(faces), faces=faces)


class FaceRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.path = os.path.join(temp.name, "session.db")

    def test_faces_survive_a_save(self):
        store = SessionStore(self.path)
        self.addCleanup(store.close)
        store.create_session("s", "C:/x")
        store.insert_photos_batch("s", [_photo("with"), _photo("without", ())])
        loaded = {p.id: p.faces for p in store.get_photos_by_session("s")}
        self.assertEqual({"with": (GOOD, BLINK, PASSER_BY), "without": ()}, loaded)

        store.update_photos_batch([_photo("with", (GOOD,))])
        self.assertEqual((GOOD,), store.get_photos_by_cluster("c")[0].faces)

    def test_a_session_from_before_opens_without_faces(self):
        store = SessionStore(self.path)
        store.create_session("s", "C:/x")
        store.insert_photos_batch("s", [_photo()])
        store.close()
        conn = sqlite3.connect(self.path)
        conn.execute("ALTER TABLE photos DROP COLUMN faces")
        conn.execute("PRAGMA user_version=9")
        conn.commit()
        conn.close()

        store = SessionStore(self.path)
        self.addCleanup(store.close)
        photo = store.get_photos_by_session("s")[0]
        self.assertEqual(((), 3), (photo.faces, photo.face_count))
        self.assertEqual(SCHEMA_VERSION, store._conn.execute("PRAGMA user_version").fetchone()[0])

    def test_what_is_wrong_with_a_face(self):
        self.assertIsNone(find_face_problem(GOOD))
        self.assertEqual("eyes closed or down", find_face_problem(BLINK))
        self.assertEqual("not sharp", find_face_problem(Face(0, 0, 1, 1, True, 5.0, 0.9)))
        self.assertEqual("not clearly visible", find_face_problem(Face(0, 0, 1, 1, True, 90.0)))
        self.assertIsNone(find_face_problem(PASSER_BY))

    def test_eyes_are_only_judged_on_a_face_turned_to_the_camera(self):
        side_on = Face(0, 0, 1, 1, True, 90.0, eyes_open=0.1, smile=0.0, frontal=0.2)
        self.assertIsNone(find_face_problem(side_on))
        alone = _photo(faces=(side_on,))
        alone.brightness, alone.sharpness, alone.face_sharpness, alone.eyes_open_score = 128.0, 150.0, 90.0, 0.1
        self.assertIsNone(find_fault(alone))
        alone.faces = (BLINK,)
        self.assertEqual("Eyes closed", find_fault(alone))

    def test_faces_that_cannot_be_judged_do_not_lower_the_average(self):
        big, small, flat = FaceBox(0, 0, 20, 20, 1, True), FaceBox(0, 0, 10, 10, 1, True), FaceBox(0, 0, 90, 90, 1, True)
        self.assertAlmostEqual(100.0, average_face_sharpness([big, small, flat], [120.0, 20.0, 0.0]))
        self.assertEqual(0.0, average_face_sharpness([flat], [0.0]))

    def test_a_changed_decision_is_the_users_own(self):
        photo = _photo()
        kept = Suggestion(Verdict.KEEP, "Best of its moment")
        photo.verdict = Verdict.KEEP
        self.assertEqual("Best of its moment", explain(photo, kept))
        photo.verdict = Verdict.ARCHIVE
        self.assertEqual("Your choice", explain(photo, kept))
        self.assertEqual("", explain(photo, None))


class ShowFacesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_marks_name_the_problem_and_leave_passers_by_gray(self):
        marks = face_marks(_photo())
        self.assertEqual(["", "eyes closed or down", ""], [m.text for m in marks])
        self.assertEqual(3, len({m.color for m in marks}))

    def test_compare_shows_the_reason_and_the_faces_on_request(self):
        dialog = CompareDialog([_photo("a"), _photo("b", ())], image_px=320, reasons={"a": "Almost as good"})
        self.addCleanup(dialog.deleteLater)
        texts = [label.text() for label in dialog.findChildren(type(dialog._panels[0]._verdict_label))]
        self.assertIn("Almost as good", texts)
        self.assertFalse(dialog._faces_check.isHidden())
        self.assertEqual([], dialog._panels[0].view._marks)
        dialog._faces_check.setChecked(True)
        self.assertEqual([3, 0], [len(p.view._marks) for p in dialog._panels])
        dialog._faces_check.setChecked(False)
        self.assertEqual([0, 0], [len(p.view._marks) for p in dialog._panels])

    def test_no_faces_no_button(self):
        dialog = CompareDialog([_photo("a", ()), _photo("b", ())], image_px=320)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog._faces_check.isHidden())

    def test_f_shows_the_faces_in_the_large_view_and_follows_the_photo(self):
        viewer = PhotoViewer([_photo("a"), _photo("b", (GOOD,))], 0, reason_for=lambda p: "Best of its moment")
        self.addCleanup(viewer.deleteLater)
        self.assertIn("Best of its moment", viewer._verdict.text())
        QTest.keyClick(viewer, Qt.Key_F)
        self.assertEqual(3, len(viewer._view._marks))
        QTest.keyClick(viewer, Qt.Key_Right)
        self.assertEqual(1, len(viewer._view._marks))

    def test_the_box_is_drawn_where_the_face_is(self):
        dialog = CompareDialog([_photo("a", (GOOD,)), _photo("b", ())], image_px=400)
        self.addCleanup(dialog.deleteLater)
        view = dialog._panels[0].view
        view.setFixedSize(400, 400)
        white = QImage(400, 400, QImage.Format_RGB32)
        white.fill(Qt.white)
        view.set_image(white)
        dialog._faces_check.setChecked(True)
        shot = view.grab().toImage()
        ratio = shot.width() / view.width()
        edge = shot.pixelColor(round(40 * ratio), round(160 * ratio))       # left edge: x 0.1, y 0.4
        middle = shot.pixelColor(round(100 * ratio), round(160 * ratio))
        self.assertEqual("#2e7d32", edge.name())
        self.assertEqual("#ffffff", middle.name())


if __name__ == "__main__":
    unittest.main()
