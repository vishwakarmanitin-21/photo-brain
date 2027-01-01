"""UX-32: similar shots side by side, every photo in one list, one click to change a choice."""
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import EXACT_COPY, Amount, Suggestion, suggest
from app.core.models import Face, Verdict
from app.core.moments import describe, group_moments
from app.ui.final_check_view import ASIDE, KEEPING, SHOTS, FinalCheckView, _TAB_TEXT
from app.ui.moment_rows import _worse_faces
from tests.test_final_check import LOOK_A2, _clusters, _library, _photo


def _face(eyes=0.9, smile=0.5, sharp=90.0, frontal=0.9, x=0.4, main=True) -> Face:
    return Face(x, 0.2, 0.1, 0.1, main, sharp, eyes, smile, frontal)


class GroupingTests(unittest.TestCase):
    def _moments(self, photos):
        return group_moments(photos, suggest(photos, Amount.BALANCED))

    def test_the_kept_shot_comes_first_then_the_closest_rival(self):
        moments = self._moments(_library())
        self.assertEqual([["best", "close", "weak"]], [[p.id for p in m.shots] for m in moments])
        self.assertTrue(moments[0].unsure)

    def test_copies_are_no_choice(self):
        photos = [_photo("a", 0), _photo("a2", 0, sha256="a")]
        self.assertEqual([], self._moments(photos))

    def test_copy_of_a_rival_is_left_out_and_named(self):
        photos = _library() + [_photo("close2", 20, 0.695, LOOK_A2, sha256="close")]
        (moment,) = self._moments(photos)
        self.assertEqual(1, sum(p.sha256 == "close" for p in moment.shots))
        self.assertEqual(["close"], [p.sha256 for p in moment.copies])

    def test_a_moment_that_is_not_kept_at_all_is_not_shown(self):
        photos = _library()[:3]
        suggestions = {**suggest(photos, Amount.BALANCED), "best": Suggestion(Verdict.ARCHIVE, "Weaker than others that day")}
        self.assertEqual([], group_moments(photos, suggestions))


class ReasonTests(unittest.TestCase):
    def _says(self, faces, kept_faces, reason="Better shot kept", **photo):
        kept = _photo("kept", 0, faces=tuple(kept_faces))
        return describe(_photo("other", 5, faces=tuple(faces), **photo), Suggestion(Verdict.ARCHIVE, reason), kept)

    def test_says_what_is_weaker(self):
        self.assertEqual("Eyes less open", self._says([_face(eyes=0.4)], [_face()]))
        self.assertEqual("Faces less sharp", self._says([_face(sharp=30.0)], [_face()]))
        self.assertEqual("Smiling less", self._says([_face(smile=0.1)], [_face(smile=0.8)]))
        self.assertEqual("Fewer faces to be seen", self._says([_face()], [_face(), _face(x=0.7)]))
        self.assertEqual("Somebody looks away", self._says([_face(frontal=0.0)], [_face()]))
        self.assertEqual("Less sharp", self._says([], [], sharpness=40.0))
        self.assertEqual("Darker", self._says([], [], brightness=70.0))

    def test_claims_nothing_about_a_small_difference(self):
        self.assertEqual("Much the same", self._says([_face(eyes=0.8, smile=0.4, sharp=70.0)], [_face()]))

    def test_a_reason_that_says_enough_stays(self):
        self.assertEqual("Eyes closed", self._says([_face(sharp=20.0)], [_face()], reason="Eyes closed"))

    def test_a_problem_that_every_shot_has_is_not_marked(self):
        a, b = _photo("a", 0), _photo("b", 5)
        shut, shut2, fine = _face(eyes=0.1), _face(eyes=0.2), _face()
        self.assertEqual(set(), _worse_faces([a, b], {"a": [shut], "b": [shut2]}))
        self.assertEqual({shut}, _worse_faces([a, b], {"a": [shut], "b": [fine]}))
        self.assertEqual(set(), _worse_faces([a, b], {"a": [shut], "b": [None]}))


class ScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, photos=None, **size):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(size.get("width", 1100), 700)
        view.show()
        self.photos = {p.id: p for p in (photos or _library())}
        view.load(self.photos.values(), _clusters(self.photos.values()), Amount.BALANCED, False)
        self.app.processEvents()
        return view

    def _kept(self):
        return {i for i, p in self.photos.items() if p.verdict == Verdict.KEEP}

    def test_every_photo_is_in_exactly_one_list(self):
        photos = _library() + [_photo("copy", 0, sha256="best"), _photo("bill", 3000, clutter=2.0),
                               _photo("dead", 2000, 0.0, sharpness=0.0, brightness=0.0),
                               _photo("dark", 4000, 0.05, sharpness=1.0, brightness=5.0)]
        view = self._view(photos)
        for step in (lambda: None, lambda: view._keep_only("best", "weak"), lambda: view._keep_all("best"),
                     lambda: view._decide(["later", "bill"], Verdict.KEEP), lambda: view._choose_amount(Amount.BEST)):
            step()
            listed = [p.id for tab in _TAB_TEXT for p in view._in_tab(tab)]
            self.assertEqual(sorted(self.photos), sorted(listed))

    def test_a_click_keeps_that_shot_and_only_that_one(self):
        view = self._view()
        view._rows._shot("weak").picture.click()
        self.assertEqual({"weak", "later"}, self._kept())
        view.undo_last_change()
        self.assertEqual({"best", "later"}, self._kept())
        self.assertFalse(any(p.user_override for p in self.photos.values()))

    def test_a_click_on_the_kept_one_says_it_is_right(self):
        view = self._view()
        self.assertIn("1 is worth a quick look", view._subline.text())
        view._rows._shot("best").picture.click()
        self.assertEqual({"best", "later"}, self._kept())
        self.assertIn("Everything is decided", view._subline.text())
        self.assertEqual("Similar shots  1", view._tab_buttons[SHOTS].text())
        self.assertTrue(view._rows.cards["best"]._mark.isHidden())

    def test_keep_too_keep_all_and_back(self):
        view = self._view()
        view._rows._shot("close").verdict_btn.click()
        self.assertEqual({"best", "close", "later"}, self._kept())
        card = view._rows.cards["best"]
        self.assertEqual("Keep all", card._all.text())
        card._all.click()
        self.assertEqual({"best", "close", "weak", "later"}, self._kept())
        self.assertEqual("Keep only the best", card._all.text())
        card._all.click()
        self.assertEqual({"best", "later"}, self._kept())

    def test_keyboard(self):
        view = self._view(_library() + [_photo("x", 5000), _photo("y", 5005, 0.4)])
        rows = view._rows
        QTest.keyClick(rows, Qt.Key_Down)
        self.assertEqual(["best"], rows.selected_ids())
        QTest.keyClick(rows, Qt.Key_Right)
        self.assertEqual(["close"], rows.selected_ids())
        QTest.keyClick(rows, Qt.Key_3)
        self.assertEqual({"weak", "later", "x"}, self._kept())
        QTest.keyClick(rows, Qt.Key_Down)
        self.assertEqual(["x"], rows.selected_ids())
        QTest.keyClick(rows, Qt.Key_2)
        self.assertEqual({"weak", "later", "y"}, self._kept())
        QTest.keyClick(rows, Qt.Key_K)
        QTest.keyClick(rows, Qt.Key_Left)
        QTest.keyClick(rows, Qt.Key_K)
        self.assertEqual({"weak", "later", "x", "y"}, self._kept())
        QTest.keyClick(rows, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual({"weak", "later", "y"}, self._kept())

    def test_unsure_moments_come_first(self):
        sure = [_photo("a", 0, 0.8), _photo("b", 5, 0.4)]
        unsure = [_photo("c", 5000, 0.700), _photo("d", 5020, 0.695, LOOK_A2)]
        view = self._view(sure + unsure)
        self.assertEqual(["c", "a"], [m.id for m in view._rows._order])
        self.assertEqual(2, sum(not h.isHidden() for h in view._rows._headings.values()))

    def test_a_long_moment_is_turned_page_by_page_beside_the_kept_shot(self):
        view = self._view([_photo(f"s{i:02}", i, 0.8 - i / 100) for i in range(18)])
        card = view._rows.cards["s00"]
        seen = []
        for _ in range(20):
            shown = [s.picture.photo.id for s in card.shots]
            self.assertEqual("s00", shown[0])
            seen += shown[1:]
            card._more.click()
            if card._page == 0:
                break
        self.assertEqual(17, len(seen))
        self.assertEqual(17, len(set(seen)))
        view._rows.select("s17")
        self.assertIsNotNone(view._rows._shot("s17"))

    def test_cards_fit_the_window_and_do_not_overlap(self):
        photos = [_photo(f"m{m:02}-{s}", m * 900 + s, 0.8 - s / 100) for m in range(12) for s in range(2 + m % 4)]
        for width in (820, 1100, 1900):
            view = self._view(photos, width=width)
            rows = view._rows
            boxes = [card.geometry() for card in rows.cards.values()]
            self.assertTrue(boxes)
            for i, box in enumerate(boxes):
                self.assertLessEqual(box.right(), rows.viewport().width())
                self.assertFalse(any(box.intersects(other) for other in boxes[i + 1:]))
            for card in rows.cards.values():
                self.assertLessEqual(card.sizeHint().height(), card.height())
            self.assertEqual({m.id for m in view._rows_of}, {m.id for m in rows._order})

    def test_the_date_has_its_year_and_its_row_fits_the_narrowest_card(self):
        # Two tall phone pictures next to each other make the narrowest card there is.
        photos = [_photo("a", 0, 0.700), _photo("b", 3, 0.695)]
        with patch("app.ui.moment_rows.upright_size", return_value=QSize(1080, 2160)):
            for width in (820, 1450):
                for zoom in (100, 150):
                    view = self._view(photos, width=width)
                    view.set_zoom(zoom)
                    self.app.processEvents()
                    card = next(iter(view._rows.cards.values()))
                    for _ in range(2):      # keeping one, then keeping all
                        self.assertIn("2026", card._when.text())
                        self.assertEqual("30 Nov 2026, 10:00", card._when.toolTip())
                        # Without a screen the font is a much wider stand-in, and even the shortest words are too long.
                        if card._head.minimumSize().width() > card.width() - 2 * 10:
                            self.assertEqual(("30 Nov 2026", "Compare"), (card._when.text(), card._compare.text()))
                        view._rows.keep_all_requested.emit(card.moment.id)
                        card = next(iter(view._rows.cards.values()))

    def test_five_thousand_moments_open_and_scroll_quickly(self):
        photos = [_photo(f"m{m:04}-{s}", m * 900 + s, 0.8 - s / 100) for m in range(5000) for s in range(2)]
        start = time.perf_counter()
        view = self._view(photos)
        self.assertLess(time.perf_counter() - start, 5.0)
        self.assertLess(len(view._rows.cards), 40)
        start = time.perf_counter()
        bar = view._rows.verticalScrollBar()
        for step in range(20):
            bar.setValue(bar.maximum() * step // 20)
        self.assertLess(time.perf_counter() - start, 3.0)

    def test_copy_of_a_rival_is_set_aside_without_a_question(self):
        view = self._view(_library() + [_photo("close2", 20, 0.695, LOOK_A2, sha256="close")])
        (copy,) = view._in_tab(ASIDE)
        self.assertEqual(EXACT_COPY, view._reason(copy))
        self.assertEqual(0, view._to_check(ASIDE))

    def test_no_empty_tab_when_nothing_is_similar(self):
        view = self._view([_photo("a", 0), _photo("b", 900)])
        self.assertTrue(view._tab_buttons[SHOTS].isHidden())
        self.assertEqual(KEEPING, view._tab)


if __name__ == "__main__":
    unittest.main()
