"""PERF-07: the detailed review builds cards only for the photos on screen, so a
folder of any size is as quick as a small one, and every photo can be reached."""
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from app.core.models import Cluster, Photo, Verdict
from app.ui import review_view
from app.core.review_rules import VIEW_ALL
from app.ui.review_view import ReviewView

N = 3000


def _p(i):
    return Photo(id=f"p{i:04d}", filepath=f"C:/x/p{i:04d}.jpg", filename=f"p{i:04d}.jpg",
                 file_size=1, sharpness=100.0, brightness=120.0, quality_score=1 - i / N,
                 verdict=Verdict.REVIEW, cluster_id=f"c{i // 3}")


class TileAreaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.photos = [_p(i) for i in range(N)]
        groups = {}
        for p in self.photos:
            groups.setdefault(p.cluster_id, []).append(p)
        self.view = ReviewView()
        self.addCleanup(self.view.deleteLater)
        self.addCleanup(self.view.close)
        self.view.resize(1400, 900)
        self.view.show()
        self.view.load_data([Cluster(id=c, label=c, member_count=3) for c in groups], groups)
        self.view._view_combo.setCurrentText(VIEW_ALL)
        self.app.processEvents()
        self.grid = self.view._grid

    def _to_the_end(self):
        bar = self.grid.verticalScrollBar()
        bar.setValue(bar.maximum())

    def test_all_photos_are_there_but_few_cards_are_built(self):
        self.assertEqual(N, len(self.view.shown_photos()))
        self.assertLess(len(self.view._thumb_widgets), 80)
        self._to_the_end()
        self.assertIn(self.photos[-1].id, self.grid.on_screen())
        self.assertNotIn(self.photos[0].id, self.view._thumb_widgets)
        self.assertLess(len(self.view._thumb_widgets), 80)

    def test_cards_fill_the_window_without_overlap(self):
        self.grid.verticalScrollBar().setValue(5000)
        cards = [w.geometry() for w in self.view._thumb_widgets.values()]
        self.assertFalse(any(a.intersects(b) for i, a in enumerate(cards) for b in cards[i + 1:]))
        self.assertLessEqual(min(c.top() for c in cards), 0)
        self.assertGreaterEqual(max(c.bottom() for c in cards), self.grid.viewport().height())

    def test_a_decision_reaches_selected_photos_that_have_no_card(self):
        self.view._select_all_shown()
        self.view._set_selected_verdict(Verdict.ARCHIVE)
        self.assertTrue(all(p.verdict == Verdict.ARCHIVE and p.user_override for p in self.photos))
        self.view._undo_verdict()

    def test_a_card_button_decides_for_the_whole_selection(self):
        self.view._select_all_shown()
        first = self.view._thumb_widgets[self.photos[0].id]
        first._on_verdict_btn(Verdict.KEEP)
        self.assertEqual(Verdict.KEEP, self.photos[-1].verdict)

    def test_cards_built_later_show_selection_and_decision(self):
        self.view._select_all_shown()
        self.view._set_selected_verdict(Verdict.KEEP)
        self._to_the_end()
        card = self.view._thumb_widgets[self.photos[-1].id]
        self.assertTrue(card._selected)
        self.assertEqual("K", card._verdict_badge.text())

    def test_keyboard_moves_scroll_the_photo_into_view(self):
        self.view._select_photo(self.photos[0].id)
        for _ in range(20):
            self.view._select_photo_below()
            self.assertIn(self.view._selected_photo_id, self.grid.on_screen())
        self.assertEqual(self.photos[20 * self.grid.columns].id, self.view._selected_photo_id)

    def test_zooming_keeps_the_place(self):
        self.grid.verticalScrollBar().setValue(20_000)
        before = self.grid.on_screen()[0]
        self.view._on_zoom_changed(300)
        self.assertIn(before, self.grid.on_screen())
        self.view._on_zoom_changed(140)
        self.assertIn(before, self.grid.on_screen())

    def test_narrowing_the_window_keeps_the_place(self):
        self.grid.verticalScrollBar().setValue(20_000)
        before = self.grid.on_screen()[0]
        self.view.resize(1150, 900)
        self.app.processEvents()
        self.assertIn(before, self.grid.on_screen())

    def test_every_card_has_the_same_size_with_or_without_its_picture(self):
        card = self.view._thumb_widgets[self.photos[0].id]
        empty = card.size()
        for shape in ((300, 200), (200, 300), (300, 40)):
            card.set_pixmap(QPixmap(*shape))
            self.assertEqual(empty, card.size())

    def test_sharp_pictures_are_asked_for_on_screen_first(self):
        asked = []
        self.view.previews_requested.connect(lambda photos, step: asked.append([p.id for p in photos]))
        self.view._on_zoom_changed(600)
        self.view._apply_zoom_change_immediately()
        seen = self.grid.on_screen()
        self.assertEqual(seen, asked[-1][:len(seen)])
        self.assertLess(len(asked[-1]), 40)
        self._to_the_end()
        end = time.time() + 2
        while len(asked) < 2 and time.time() < end:
            self.app.processEvents()
        self.assertIn(self.photos[-1].id, asked[-1])

    def test_sharp_pictures_survive_a_group_switch_within_the_memory_limit(self):
        self.view._on_zoom_changed(400)
        self.view._apply_zoom_change_immediately()
        step = self.view._preview_pixmap_size
        picture = QPixmap(100, 100)
        with patch.object(review_view, "PREVIEW_MEMORY", 5 * 100 * 100 * 4):
            for p in self.photos[:9]:
                self.view.on_preview_ready(p.id, step, picture.toImage())
        self.assertEqual([p.id for p in self.photos[4:9]], list(self.view._preview_pixmaps))
        self.view._view_combo.setCurrentIndex(0)
        self.assertEqual(5, len(self.view._preview_pixmaps))

    def test_nothing_to_show_leaves_nothing_to_decide_on(self):
        self.view._select_all_shown()
        self.view._search_box.setText("no such photo")
        self.view.flush_search()
        self.assertEqual({}, self.view._thumb_widgets)
        self.view._set_selected_verdict(Verdict.DELETE)
        self.assertFalse(any(p.verdict == Verdict.DELETE for p in self.photos))


if __name__ == "__main__":
    unittest.main()
