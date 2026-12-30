"""The windows for copying, arranging and freeing space (FEAT-14, 16, 21)."""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QProgressDialog, QPushButton

from app.core.arrange import Arrange
from app.core.auto_shortlist import Suggestion
from app.core.copy_out import Group
from app.core.models import Photo, Verdict
from app.ui.copy_dialog import CopyDialog
from app.ui.dialogs import ApplyConfirmDialog, FreeSpaceDialog, run_with_progress
from app.util.recycle_bin import recycle_bin_room
from app.workers.task_worker import TaskStopped


def _photo(pid, verdict, size=1000) -> Photo:
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=size, sharpness=100.0,
                 brightness=120.0, verdict=verdict)


class _Windows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])


class CopyDialogTests(_Windows):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.target = os.path.join(folder.name, "in"), os.path.join(folder.name, "out", "new")
        os.makedirs(self.source)
        self.photos = [_photo("k1", Verdict.KEEP), _photo("k2", Verdict.KEEP), _photo("a", Verdict.ARCHIVE)]
        self.suggestions = {p.id: Suggestion(p.verdict, "x") for p in self.photos}

    def _dialog(self, only_family=False, target=None, photos=None) -> CopyDialog:
        dialog = CopyDialog(photos or self.photos, self.suggestions, only_family, self.source,
                            Arrange.EVENTS, self.target if target is None else target)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_kept_photos_only_unless_the_family_was_chosen(self):
        self.assertEqual({Group.BEST}, {g for g, photos in self._dialog().groups().items() if photos})
        self.assertEqual({Group.BEST, Group.REST}, {g for g, photos in self._dialog(only_family=True).groups().items() if photos})

    def test_ready_with_a_folder_that_does_not_exist_yet(self):
        dialog = self._dialog()
        self.assertTrue(dialog._ok.isEnabled())
        self.assertIn("2 to copy", dialog._note.text())
        self.assertEqual((Arrange.EVENTS, os.path.normpath(self.target)), (dialog.arrange(), dialog.target()))

    def test_what_cannot_be_copied_is_explained(self):
        for target, words in (("", "Choose the folder"), ("somewhere", "can't be reached"), (self.source, "outside"),
                              (os.path.join(self.source, "sub"), "outside")):
            dialog = self._dialog(target=target)
            self.assertFalse(dialog._ok.isEnabled(), target)
            self.assertIn(words, dialog._note.text())
        self.assertTrue(self._dialog(target=self.source + "2")._ok.isEnabled())     # beside it, not in it
        dialog = self._dialog()
        dialog._group_boxes[Group.BEST].setChecked(False)
        self.assertIn("nothing to copy", dialog._note.text())
        self.assertIn("enough room", self._dialog(photos=[_photo("k1", Verdict.KEEP, 1 << 60)])._note.text())


class FreeSpaceTests(_Windows):
    def _dialog(self, room, size=1000):
        dialog = FreeSpaceDialog(3, size, lambda: None, room)
        self.addCleanup(dialog.deleteLater)
        return dialog, " ".join(label.text() for label in dialog.findChildren(type(dialog.layout().itemAt(0).widget())))

    def test_enter_never_moves_anything(self):
        dialog, _ = self._dialog(room=1 << 30)
        self.assertEqual("Cancel", next(b for b in dialog.findChildren(QPushButton) if b.isDefault()).text())

    def test_without_a_recycle_bin_it_is_not_offered(self):
        dialog, text = self._dialog(room=0)
        self.assertTrue(dialog.move_btn.isHidden())
        self.assertIn("no Recycle Bin", text)

    def test_more_than_the_bin_holds_is_said(self):
        self.assertIn("don't all fit", self._dialog(room=10)[1])
        self.assertNotIn("don't all fit", self._dialog(room=None)[1])
        self.assertNotIn("don't all fit", self._dialog(room=5000)[1])

    def test_the_bin_of_this_drive(self):
        self.assertEqual(0, recycle_bin_room("\\\\server\\share\\photos") if os.name == "nt" else 0)
        room = recycle_bin_room(os.path.expanduser("~"))
        self.assertTrue(room is None or room >= 0)


class ArrangeAndStopTests(_Windows):
    def test_the_sort_question_remembers_and_returns_the_arrangement(self):
        dialog = ApplyConfirmDialog(2, 1, 0, 0, arrange=Arrange.ORIGINAL)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(Arrange.ORIGINAL, dialog.arrange())
        dialog._arrange.setCurrentIndex(1)
        self.assertEqual(Arrange.EVENTS, dialog.arrange())

    def test_deleting_on_a_drive_without_a_bin_is_said(self):
        with patch("app.ui.dialogs.recycle_bin_room", return_value=0):
            dialog = ApplyConfirmDialog(0, 0, 2, 0, source_folder="E:/x")
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(any("deletes these photos for good" in getattr(w, "text", lambda: "")() for w in
                            (dialog.layout().itemAt(i).widget() for i in range(dialog.layout().count())) if w))

    def test_stop_ends_the_work_at_its_next_step(self):
        steps = []

        def slow(report):
            for i in range(2000):
                report(i, 2000)
                steps.append(i)
                time.sleep(0.005)

        def press_stop():
            dialog = next((w for w in self.app.topLevelWidgets() if isinstance(w, QProgressDialog) and w.isVisible()), None)
            button = dialog and next((b for b in dialog.findChildren(QPushButton) if b.text() == "Stop"), None)
            button.click() if button else QTimer.singleShot(20, press_stop)

        QTimer.singleShot(50, press_stop)
        with self.assertRaises(TaskStopped):
            run_with_progress(None, "Copying…", slow, can_stop=True)
        self.assertTrue(0 < len(steps) < 1500, len(steps))


if __name__ == "__main__":
    unittest.main()
