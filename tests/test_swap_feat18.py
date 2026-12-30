"""FEAT-18: keep a set-aside shot instead of the kept one, in one step."""
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Amount
from app.core.models import Cluster, Photo, Verdict
from app.ui.compare_dialog import CompareDialog
from app.ui.final_check_view import ASIDE, FinalCheckView
from app.ui.photo_viewer import PhotoViewer

START = datetime(2026, 11, 30, 10, 0, 0)


def _photo(pid, at, score) -> Photo:
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1000, phash="ff00ff00ff00ff00",
                 sharpness=150.0, brightness=128.0, quality_score=score, cluster_id=f"c-{pid}", event_id="e", sha256=pid,
                 exif_datetime=(START + timedelta(seconds=at)).isoformat())


class SwapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.photos = {p.id: p for p in (_photo("best", 0, 0.8), _photo("second", 5, 0.7), _photo("third", 8, 0.6),
                                         _photo("alone", 900, 0.6))}
        self.view = self._view()

    def _view(self, applied=()):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(1100, 700)
        view.show()
        view.load(self.photos.values(), [Cluster(id=p.cluster_id, label=p.id, member_count=1, applied=p.id in applied)
                                         for p in self.photos.values()], Amount.BALANCED, False)
        view._show_tab(ASIDE)
        self.app.processEvents()
        return view

    def _kept(self):
        return {i for i, p in self.photos.items() if p.verdict == Verdict.KEEP}

    def test_one_click_changes_both_and_one_undo_brings_both_back(self):
        self.assertEqual({"best", "alone"}, self._kept())
        self.view._grid.select("second")
        self.assertTrue(self.view._swap_btn.isEnabled())
        self.view._swap_btn.click()
        self.assertEqual({"second", "alone"}, self._kept())
        self.assertIn("Keeping 2 of 4", self.view._headline.text())
        self.view.undo_last_change()
        self.assertEqual({"best", "alone"}, self._kept())
        self.assertFalse(any(p.user_override for p in self.photos.values()))

    def test_the_other_shots_now_compare_with_the_new_pick(self):
        self.view._swap("second")
        self.assertEqual("second", self.view._better("third").id)
        self.assertEqual("second", self.view._better("best").id)
        self.view._swap("third")
        self.assertEqual({"third", "alone"}, self._kept())
        self.view._swap("best")     # and back to where it began
        self.assertEqual({"best", "alone"}, self._kept())

    def test_the_new_pick_is_still_known_after_opening_the_folder_again(self):
        self.view._swap("second")
        self.assertEqual("second", self._view()._better("third").id)

    def test_only_offered_where_there_is_something_to_swap(self):
        self.assertIsNone(self.view._can_swap("alone"))
        self.assertIsNone(self.view._can_swap("best"))
        self.view._decide(["best"], Verdict.ARCHIVE)
        self.assertIsNone(self.view._can_swap("second"))    # nothing of this moment is kept
        self.view._swap("second")
        self.assertEqual({"alone"}, self._kept())

    def test_a_kept_shot_that_was_moved_already_is_left_alone(self):
        self.assertIsNone(self._view(applied=["best"])._can_swap("second"))

    def test_key_in_the_grid(self):
        self.view._grid.select("second")
        QTest.keyClick(self.view._grid, Qt.Key_S)
        self.assertEqual({"second", "alone"}, self._kept())

    def test_key_in_the_large_view(self):
        def look(viewer):
            self.assertIn("S: keep this one instead", viewer._help.text())
            QTest.keyClick(viewer, Qt.Key_S)
            self.assertIn("Your choice", viewer._verdict.text())
            viewer.deleteLater()
            return 0

        with patch.object(PhotoViewer, "exec", look):
            self.view._open_viewer("second")
        self.assertEqual({"second", "alone"}, self._kept())

    def test_keep_only_this_one_in_compare(self):
        def choose(dialog):
            next(p for p in dialog._panels if p.photo.id == "third")._only_btn.click()
            dialog.deleteLater()
            return 0

        with patch.object(CompareDialog, "exec", choose):
            self.view._compare("third")
        self.assertEqual({"third", "alone"}, self._kept())
        self.view.undo_last_change()
        self.assertEqual({"best", "alone"}, self._kept())


if __name__ == "__main__":
    unittest.main()
