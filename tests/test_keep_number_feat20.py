"""FEAT-20: keep a number of photos, with every event still in it."""
import os
import unittest
from collections import Counter
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Amount, _share_out, suggest, suggest_number
from app.core.models import Cluster, Photo, Verdict
from app.ui.final_check_view import FinalCheckView

START = datetime(2026, 11, 1, 10, 0, 0)


def _photo(event, n, score=0.6, **more) -> Photo:
    pid = f"{event}-{n:03}"
    fields = dict(sharpness=150.0, brightness=128.0, phash=f"{hash((event, n)) & (2 ** 64 - 1):016x}")
    fields.update(more)
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1000, quality_score=score,
                 cluster_id=f"c-{pid}", event_id=f"e{event}", sha256=pid,
                 exif_datetime=(START + timedelta(days=event, minutes=10 * n)).isoformat(), **fields)


def _library():
    """Three events of 60, 30 and 1 photos, ten minutes apart; the later the better."""
    return [_photo(e, n, 0.4 + n / 200) for e, size in ((1, 60), (2, 30), (3, 1)) for n in range(size)]


def _kept(suggestions):
    return {i for i, s in suggestions.items() if s.verdict == Verdict.KEEP}


class NumberTests(unittest.TestCase):
    def test_exactly_that_many_and_every_event_has_its_share(self):
        photos = _library()
        for count in (3, 10, 37, 90, 91):
            kept = _kept(suggest_number(photos, count).suggestions)
            self.assertEqual(count, len(kept))
            self.assertEqual(3, len({i[0] for i in kept}), count)
        shares = Counter(i[0] for i in _kept(suggest_number(photos, 31).suggestions))
        self.assertEqual({"1": 20, "2": 10, "3": 1}, dict(shares))

    def test_the_best_of_each_event_stay(self):
        kept = _kept(suggest_number(_library(), 10).suggestions)
        ones = sorted(i for i in kept if i.startswith("1-"))
        self.assertEqual([f"1-{n:03}" for n in range(60 - len(ones), 60)], ones)

    def test_fewer_than_events_takes_the_largest_and_says_so(self):
        chosen = suggest_number(_library(), 2)
        self.assertEqual({"1", "2"}, {i[0] for i in _kept(chosen.suggestions)})
        self.assertEqual(3, chosen.events)

    def test_more_than_there_are_keeps_what_is_worth_keeping(self):
        photos = _library() + [_photo(4, 0, 0.05, sharpness=1.0)]
        chosen = suggest_number(photos, 500)
        self.assertEqual(chosen.possible, len(_kept(chosen.suggestions)))
        self.assertEqual(_kept(suggest(photos, Amount.MORE)), _kept(chosen.suggestions))

    def test_a_small_number_means_different_moments(self):
        burst = [_photo(1, 0, 0.9 - s / 100, phash="ff00ff00ff00ff00") for s in range(5)]
        for s, photo in enumerate(burst):
            photo.id = photo.sha256 = f"b{s}"
            photo.filepath, photo.cluster_id = f"C:/x/b{s}.jpg", f"cb{s}"
            photo.exif_datetime = (START + timedelta(days=1, seconds=s)).isoformat()
        kept = _kept(suggest_number(burst + [_photo(1, n, 0.5) for n in range(20, 24)], 4).suggestions)
        self.assertEqual(1, sum(i.startswith("b") for i in kept))

    def test_shares_always_add_up(self):
        for count in range(0, 40):
            rooms = _share_out(count, {"a": 7, "b": 1, "c": 13, None: 4})
            self.assertEqual(min(count, 25), sum(rooms.values()), count)
            self.assertTrue(all(0 <= rooms[e] <= n for e, n in {"a": 7, "b": 1, "c": 13, None: 4}.items()))

    def test_videos_are_not_counted(self):
        video = _photo(1, 70, duration=30.0)
        video.filepath, video.filename = "C:/x/v.mp4", "v.mp4"
        kept = _kept(suggest_number(_library() + [video], 5).suggestions)
        self.assertEqual((6, True), (len(kept), video.id in kept))


class NumberScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, photos, count=0):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(1366, 700)
        view.show()
        self.counts = []
        view.count_changed.connect(self.counts.append)
        view.load(photos, [Cluster(id=p.cluster_id, label=p.id, member_count=1) for p in photos], Amount.BALANCED, False, count=count)
        return view

    def test_choosing_a_number_and_going_back(self):
        photos = _library()
        view = self._view(photos)
        view._choices_btn.click()
        self.assertFalse(view._number.isVisible())
        view._number_btn.click()
        self.assertTrue(view._number.isVisible())
        self.assertIn(f"Keeping {view._number.value()} of 91", view._headline.text())
        view._number.setValue(12)
        QTest.qWait(400)
        self.assertIn("Keeping 12 of 91", view._headline.text())
        self.assertEqual(12, sum(p.verdict == Verdict.KEEP for p in photos))
        view._number.setValue(2)
        QTest.qWait(400)
        self.assertIn("fewer than the 3 events", view._subline.text())
        view._amount_buttons[Amount.BALANCED].click()
        self.assertFalse(view._number.isVisible())
        self.assertIn("Keeping 91 of 91", view._headline.text())
        self.assertEqual([12, 2, 0], self.counts[1:])

    def test_a_number_chosen_before_is_still_chosen(self):
        view = self._view(_library(), count=7)
        self.assertTrue(view._number_btn.isChecked())
        self.assertEqual(7, view._number.value())
        self.assertIn("Keeping 7 of 91", view._headline.text())

    def test_what_the_user_decided_stays(self):
        photos = _library()
        view = self._view(photos, count=5)
        aside = next(p for p in photos if p.verdict == Verdict.ARCHIVE)
        view._decide([aside.id], Verdict.KEEP)
        view._number.setValue(4)
        QTest.qWait(400)
        self.assertEqual(Verdict.KEEP, aside.verdict)
        self.assertIn("Keeping 5 of 91", view._headline.text())


if __name__ == "__main__":
    unittest.main()
