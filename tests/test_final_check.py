"""The final check: the app's decision on every photo, for the user to look over."""
import os
import time
import unittest
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Amount
from app.core.models import Cluster, Photo, Verdict
from app.ui.dialogs import run_with_progress
from app.ui.final_check_view import ASIDE, KEEPING, SHOTS, FinalCheckView
from app.ui.review_view import ReviewView

START = datetime(2026, 11, 30, 10, 0, 0)
LOOK_A, LOOK_A2 = "ff00ff00ff00ff00", "ff00ff00ff00ffff"    # alike, not identical


def _photo(pid, at, score=0.7, look=LOOK_A, **kw) -> Photo:
    fields = dict(sharpness=150.0, brightness=128.0, cluster_id=f"c-{pid}", event_id="e", sha256=pid)
    fields.update(kw)
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1_000_000, phash=look,
                 quality_score=score, exif_datetime=(START + timedelta(seconds=at)).isoformat(), **fields)


def _library():
    """Two moments: best+close+weak within a minute, and one on its own later."""
    return [_photo("best", 0, 0.700), _photo("close", 20, 0.695, LOOK_A2), _photo("weak", 30, 0.5),
            _photo("later", 900, 0.6)]


def _clusters(photos, applied=()):
    return [Cluster(id=p.cluster_id, label=p.id, member_count=1, applied=p.id in applied) for p in photos]


class FinalCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, photos=None, amount=Amount.BALANCED, applied=(), can_undo=False):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(1100, 700)
        view.show()
        self.photos = {p.id: p for p in (photos or _library())}
        view.load(self.photos.values(), _clusters(self.photos.values(), applied), amount, can_undo)
        self.app.processEvents()
        return view

    def _shown(self, view):
        return [p.id for p in view.shown_photos()]

    def test_opens_on_similar_shots_with_the_kept_one_first(self):
        view = self._view()
        self.assertEqual(["best", "close", "weak"], self._shown(view))
        self.assertIn("Keeping 2 of 4 photos", view._headline.text())
        self.assertIn("Nothing has moved yet", view._subline.text())
        self.assertEqual("Similar shots  1  ·  1 to check", view._tab_buttons[SHOTS].text())

    def test_opens_on_the_kept_ones_when_nothing_is_close(self):
        view = self._view([_photo("a", 0), _photo("b", 900)])
        self.assertEqual(["a", "b"], self._shown(view))
        self.assertTrue(view._tab_buttons[KEEPING].isChecked())

    def test_changing_a_photo_counts_and_stays_in_place(self):
        view = self._view()
        view._toggle(["weak"])
        self.assertEqual(["best", "close", "weak"], self._shown(view))     # doesn't jump away under the mouse
        self.assertIn("Keeping 3 of 4", view._headline.text())
        self.assertEqual((Verdict.KEEP, True), (self.photos["weak"].verdict, self.photos["weak"].user_override))
        self.assertEqual("Your choice", view._reason(self.photos["weak"]))
        self.assertEqual(Verdict.KEEP, self.photos["best"].verdict)     # nothing else changed

    def test_undo_restores_the_suggestion(self):
        view = self._view()
        view._toggle(["close"])
        view.undo_last_change()
        self.assertEqual((Verdict.ARCHIVE, False), (self.photos["close"].verdict, self.photos["close"].user_override))
        self.assertFalse(view._undo_btn.isEnabled())

    def test_undo_after_changing_the_amount_follows_the_new_amount(self):
        view = self._view()
        view._toggle(["close"])
        view._choose_amount(Amount.MORE)
        view.undo_last_change()
        self.assertEqual(view.suggestions()["close"].verdict, self.photos["close"].verdict)

    def test_amount_keeps_the_users_own_choices(self):
        view = self._view()
        view._decide(["weak"], Verdict.KEEP)
        chosen = []
        view.amount_changed.connect(chosen.append)
        view._choose_amount(Amount.BEST)
        self.assertEqual(Verdict.KEEP, self.photos["weak"].verdict)
        self.assertEqual(["best"], chosen)

    def test_amount_buttons_say_how_many_they_keep(self):
        view = self._view()
        for amount in Amount:
            view._choose_amount(amount)
            kept = sum(p.verdict == Verdict.KEEP for p in self.photos.values())
            self.assertTrue(view._amount_buttons[amount].text().endswith(f" {kept}"))

    def test_mixed_selection_is_kept_together(self):
        view = self._view()
        view._toggle(["best", "weak"])
        self.assertEqual({Verdict.KEEP}, {self.photos[i].verdict for i in ("best", "weak")})

    def test_mouse_and_keyboard(self):
        view = self._view([_photo("close", 0, brightness=5.0, sharpness=1.0, score=0.05), _photo("later", 900)])
        self.assertEqual(ASIDE, view._tab)      # the only photo to check
        self.app.processEvents()
        grid = view._grid
        tile = grid.visualRect(grid.model().index(0))
        button = grid._tiles._parts(tile, Verdict.ARCHIVE)[2].center()
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier, button)
        self.assertEqual(Verdict.KEEP, self.photos["close"].verdict)
        picture = grid._tiles._parts(tile, Verdict.KEEP)[1].center()
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier, picture)
        self.assertEqual(["close"], grid.selected_ids())
        self.assertEqual(Verdict.KEEP, self.photos["close"].verdict)    # selecting changes nothing
        QTest.keyClick(grid, Qt.Key_A)
        self.assertEqual(Verdict.ARCHIVE, self.photos["close"].verdict)
        QTest.keyClick(grid, Qt.Key_Space)
        self.assertEqual(Verdict.KEEP, self.photos["close"].verdict)
        QTest.keyClick(grid, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(Verdict.ARCHIVE, self.photos["close"].verdict)

    def test_tiles_fill_the_row(self):
        view = self._view([_photo(f"p{i}", i * 900) for i in range(30)])
        grid = view._grid
        per_row = grid.viewport().width() // grid.gridSize().width()
        self.assertLess(grid.viewport().width() - per_row * grid.gridSize().width(), per_row + 3)
        self.assertEqual(grid.visualRect(grid.model().index(0)).top(),
                         grid.visualRect(grid.model().index(per_row - 1)).top())

    def test_sorted_photos_show_the_done_page(self):
        photos = _library()
        for p in photos:
            p.verdict = Verdict.KEEP if p.id in ("best", "later") else Verdict.ARCHIVE
        view = self._view(photos, applied=[p.id for p in photos], can_undo=True)
        self.assertEqual(1, view._pages.currentIndex())
        self.assertIn("2 photos kept. 2 photos set aside", view._done_text.text())

    def test_photos_sorted_earlier_are_left_out(self):
        view = self._view(applied=["later"], can_undo=True)
        self.assertIn("of 3 photos", view._headline.text())

    def test_unreadable_photo_is_shown_and_stays(self):
        view = self._view(_library() + [_photo("dead", 2000, 0.0, sharpness=0.0, brightness=0.0)])
        self.assertIn("1 not decided", view._subline.text())
        view._show_tab(ASIDE)
        self.assertEqual(["dead"], self._shown(view))

    def test_ten_thousand_photos_open_and_change_quickly(self):
        photos = [_photo(f"p{i:05}", i * 7, 0.4 + (i * 7919 % 500) / 1000) for i in range(10_000)]
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(1100, 700)
        view.show()
        clusters = _clusters(photos)
        start = time.perf_counter()
        view.load(photos, clusters, Amount.BALANCED, False)
        self.app.processEvents()
        opened = time.perf_counter()
        view._toggle([view.shown_photos()[0].id])
        self.app.processEvents()
        self.assertLess(opened - start, 3.0)
        self.assertLess(time.perf_counter() - opened, 0.3)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_detailed_review_fits_a_small_laptop(self):
        # UX-22: its button rows used to force the window to 1,750 pixels or more.
        view = ReviewView()
        self.addCleanup(view.deleteLater)
        self.assertLessEqual(view.minimumSizeHint().width(), 1000)

    def test_background_work_returns_its_result_and_its_error(self):
        steps = []

        def work(report):
            for i in range(3):
                report(i, 3)
                steps.append(i)
            return "done"

        self.assertEqual("done", run_with_progress(None, "Working…", work))
        self.assertEqual([0, 1, 2], steps)

        def fail(report):
            raise PermissionError("in use")

        with self.assertRaises(PermissionError):
            run_with_progress(None, "Working…", fail)


if __name__ == "__main__":
    unittest.main()
