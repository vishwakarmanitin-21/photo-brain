"""UX-34: a double-click shows a photo large and decides nothing.
UX-35: the whole final check can be made larger or smaller, and stays sharp."""
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Amount
from app.core.models import Verdict
from app.ui import theme
from app.ui.final_check_view import KEEPING, SHOTS, ZOOMS, FinalCheckView
from app.ui.photo_grid import PhotoRole
from app.ui.photo_viewer import PhotoViewer
from app.util.app_settings import AppSettings
from qt_photo_folder import photo_folder
from tests.test_final_check import LOOK_A2, _clusters, _library, _photo


class _Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, photos=None, width=1300):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.resize(width, 800)
        view.show()
        self.photos = {p.id: p for p in (photos or _library())}
        view.load(self.photos.values(), _clusters(self.photos.values()), Amount.BALANCED, False)
        self.app.processEvents()
        return view

    def _kept(self):
        return {i for i, p in self.photos.items() if p.verdict == Verdict.KEEP}

    def _wait(self, ready, seconds=10):
        end = time.monotonic() + seconds
        while not ready() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.005)
        return ready()


class DoubleClickTests(_Screen):
    def _double_click(self, view, widget, at=None):
        """Through the window, as Windows sends it: press, release, press again, release."""
        opened = []

        def look(viewer):
            opened.append(viewer.current_photo().id)
            viewer.deleteLater()
            return 0

        window = view.windowHandle()
        place = widget.mapTo(view, at or widget.rect().center())
        with patch.object(PhotoViewer, "exec", look):
            QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, place)
            self.app.processEvents()
        return opened

    def test_opens_a_shot_and_changes_nothing(self):
        view = self._view()
        for shot in ("weak", "best", "close"):
            self.assertEqual([shot], self._double_click(view, view._rows._shot(shot).picture))
            self.assertEqual({"best", "later"}, self._kept())
        self.assertFalse(any(p.user_override for p in self.photos.values()))
        self.assertFalse(view._undo_btn.isEnabled())
        self.assertFalse(view._rows.cards["best"]._mark.isHidden())     # still to be checked

    def test_an_earlier_choice_stays(self):
        view = self._view()
        QTest.mouseClick(view._rows._shot("weak").picture, Qt.LeftButton)
        self.assertEqual({"weak", "later"}, self._kept())
        for shot in ("weak", "close"):
            self._double_click(view, view._rows._shot(shot).picture)
            self.assertEqual({"weak", "later"}, self._kept())
        view.undo_last_change()
        self.assertEqual({"best", "later"}, self._kept())

    def test_one_click_works_after_a_double_click(self):
        view = self._view()
        self._double_click(view, view._rows._shot("weak").picture)
        QTest.mouseClick(view._rows._shot("weak").picture, Qt.LeftButton)
        self.assertEqual({"weak", "later"}, self._kept())

    def test_opens_a_single_photo_too(self):
        view = self._view()
        view._show_tab(KEEPING)
        self.app.processEvents()
        grid = view._grid
        tile = grid.visualRect(grid.model().index(0))
        spot = QPoint(tile.center().x(), tile.top() + tile.height() // 3)
        with patch.object(grid, "cursor", lambda: type("C", (), {"pos": lambda _: grid.viewport().mapToGlobal(spot)})()):
            self.assertEqual(["later"], self._double_click(view, grid.viewport(), spot))
        self.assertEqual({"best", "later"}, self._kept())


class LargeViewTests(_Screen):
    def _open(self, view, photo_id):
        with patch.object(PhotoViewer, "exec", lambda viewer: self.addCleanup(viewer.deleteLater) or setattr(self, "viewer", viewer)):
            view._open_viewer(photo_id)
        return self.viewer

    def test_buttons_decide(self):
        viewer = self._open(self._view(), "weak")
        self.assertIn("Shot 3 of 3", viewer._title.text())
        self.assertNotIn("Quality", viewer._title.text())
        self.assertEqual("Keep this one instead", viewer._swap_btn.text())
        viewer._swap_btn.click()
        self.assertEqual({"weak", "later"}, self._kept())
        self.assertTrue(viewer._swap_btn.isHidden())
        viewer._back_btn.click()
        self.assertEqual(("close", "Keep this one too"), (viewer.current_photo().id, viewer._side_btn.text()))
        viewer._side_btn.click()
        self.assertEqual({"close", "weak", "later"}, self._kept())
        self.assertEqual("Keep only this one", viewer._swap_btn.text())
        viewer._swap_btn.click()
        self.assertEqual({"close", "later"}, self._kept())
        QTest.keyClick(viewer, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual({"close", "weak", "later"}, self._kept())

    def test_an_unsure_choice_can_be_confirmed(self):
        view = self._view()
        viewer = self._open(view, "best")
        self.assertEqual("Yes, keep this one", viewer._swap_btn.text())
        viewer._swap_btn.click()
        self.assertEqual(0, view._to_check(SHOTS))

    def test_nothing_goes_to_the_recycle_bin_from_here(self):
        viewer = self._open(self._view(), "weak")
        for key in (Qt.Key_D, Qt.Key_Delete, Qt.Key_R):
            QTest.keyClick(viewer, key)
        self.assertEqual({Verdict.KEEP, Verdict.ARCHIVE}, {p.verdict for p in self.photos.values()})
        self.assertEqual({"best", "later"}, self._kept())

    def test_the_zoom_stays_among_the_shots_of_one_moment(self):
        with photo_folder() as folder:
            photos = _library() + [_photo("x", 5000), _photo("y", 5005, 0.4)]
            for photo in photos:
                photo.filepath = f"{folder}/{photo.id}.jpg"
                image = QImage(3000, 2000, QImage.Format_RGB32)
                image.fill(QColor("teal"))
                image.save(photo.filepath)
            viewer = self._open(self._view(photos), "best")
            viewer.resize(1000, 700)
            self.assertTrue(self._wait(viewer._view.has_image))
            viewer._view.set_view(4.0, 0.3, 0.6)
            before = viewer._view.view()
            for step in (1, 1, -1):
                viewer._go(step)
                self.assertTrue(self._wait(viewer._view.has_image))
                for was, now in zip(before, viewer._view.view()):
                    self.assertAlmostEqual(was, now, places=3)
            viewer._go(3 - viewer._index)       # another moment starts with the whole photo
            self.assertTrue(self._wait(viewer._view.has_image))
            self.assertTrue(viewer._view.is_fit())


class ZoomTests(_Screen):
    def _many(self):
        return [_photo(f"m{m:02}-{s}", m * 900 + s, 0.8 - s / 100) for m in range(12) for s in range(3)] + [
            _photo(f"s{n:02}", 50_000 + n * 900) for n in range(40)]

    def _wheel(self, view, turn, modifiers=Qt.ControlModifier):
        port = view._list().viewport()
        at = QPointF(port.rect().center())
        QApplication.sendEvent(port, QWheelEvent(at, port.mapToGlobal(at), QPoint(), QPoint(0, turn), Qt.NoButton,
                                                 modifiers, Qt.NoScrollPhase, False))

    def test_pictures_texts_and_buttons_grow_together(self):
        view = self._view(self._many(), width=3200)     # texts are wide without a real screen
        shot = lambda: view._rows._shot("m00-0")
        before = [shot().picture.height(), shot().verdict_btn.sizeHint().height(), view._headline.sizeHint().height(),
                  view._sort_btn.sizeHint().height(), view._tab_buttons[SHOTS].sizeHint().height()]
        view.set_zoom(150)
        self.app.processEvents()
        after = [shot().picture.height(), shot().verdict_btn.sizeHint().height(), view._headline.sizeHint().height(),
                 view._sort_btn.sizeHint().height(), view._tab_buttons[SHOTS].sizeHint().height()]
        for small, large in zip(before, after):
            self.assertAlmostEqual(1.5, large / small, delta=0.17)
        view.set_zoom(100)
        self.assertEqual(before[2:], [view._headline.sizeHint().height(), view._sort_btn.sizeHint().height(),
                                      view._tab_buttons[SHOTS].sizeHint().height()])

    def test_nothing_is_cut_off_in_any_size(self):
        for width in (1000, 1300, 1900):
            view = self._view(self._many(), width=width)
            width = view.width()
            for zoom in ZOOMS:
                view.set_zoom(zoom)
                self.app.processEvents()
                self.assertEqual(width, view.width(), "the window was forced wider")
                if zoom >= 100:
                    self.assertLessEqual(view._check_page.minimumSizeHint().width(), max(width, view.minimumWidth()))
                for card in view._rows.cards.values():
                    self.assertLessEqual(card.sizeHint().height(), card.height(), (width, zoom))
                    self.assertLessEqual(card.geometry().right(), view._rows.viewport().width(), (width, zoom))
                places = [card.geometry() for card in view._rows.cards.values()]
                self.assertFalse(any(a.intersects(b) for i, a in enumerate(places) for b in places[:i]), (width, zoom))

    def test_wheel_keys_and_buttons(self):
        view = self._view(self._many())
        told = []
        view.zoom_changed.connect(told.append)
        self._wheel(view, 120)
        self._wheel(view, 60)
        self._wheel(view, 60)       # a touchpad sends small turns
        self._wheel(view, -120)
        self._wheel(view, -120, Qt.NoModifier)      # this only scrolls
        self.assertEqual([110, 125, 110], told)
        view._larger_btn.click()
        view._usual_btn.click()
        view._smaller_btn.click()
        self.assertEqual([125, 100, 90], told[3:])
        self.assertEqual("90%", view._usual_btn.text())
        for _ in range(10):
            view._zoom_step(1)
        self.assertEqual(ZOOMS[-1], view.zoom())
        self.assertFalse(view._larger_btn.isEnabled())

    def test_you_stay_where_you_were(self):
        view = self._view(self._many())
        bar = view._rows.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        first = view._rows._first_on_screen().id
        view.set_zoom(150)
        self.assertEqual(first, view._rows._first_on_screen().id)
        view._show_tab(KEEPING)
        self.app.processEvents()
        grid = view._grid
        grid.verticalScrollBar().setValue(grid.verticalScrollBar().maximum() // 2)
        first = grid.indexAt(QPoint(20, 20)).data(PhotoRole).id
        view.set_zoom(100)
        self.app.processEvents()
        self.assertTrue(grid.viewport().rect().intersects(grid.visualRect(grid._model.index_of(first))))

    def test_large_tiles_are_loaded_from_the_photos(self):
        with photo_folder() as folder:
            photos = [_photo(f"s{n}", n * 900) for n in range(4)]
            for photo in photos:
                photo.filepath, photo.thumb_path = f"{folder}/{photo.id}.jpg", f"{folder}/{photo.id}-small.jpg"
                image = QImage(3000, 2000, QImage.Format_RGB32)
                image.fill(QColor("teal"))
                image.save(photo.filepath)
                image.scaled(320, 213).save(photo.thumb_path)
            view = self._view(photos)
            view._show_tab(KEEPING)
            self.assertEqual(0, view._grid._tiles.sharp_px)
            view.set_zoom(200)
            grid = view._grid
            self.assertTrue(self._wait(lambda: grid.grab() and all(grid._close.get(p) for p in photos)))
            for photo in photos:
                self.assertGreaterEqual(grid._close.get(photo).picture.width(),
                                        grid._tiles.picture_width(grid.gridSize().width()))
            view.deleteLater()

    def test_the_size_is_remembered(self):
        with photo_folder() as folder:
            store = QSettings(f"{folder}/s.ini", QSettings.IniFormat)
            settings = AppSettings(store)
            self.assertEqual(100, settings.check_zoom())
            settings.save_check_zoom(125)
            self.assertEqual(125, AppSettings(store).check_zoom())
            store.sync()

    def test_a_style_grows_with_everything_in_it(self):
        from PySide6.QtWidgets import QPushButton
        button = QPushButton("x")
        self.addCleanup(button.deleteLater)
        button.setStyleSheet("font-size: 10pt; padding: 7px 0px; border: 1px solid #1F6FEB;")
        theme.zoom_style(button, 1.5)
        self.assertEqual("font-size: 15.0pt; padding: 10px 0px; border: 2px solid #1F6FEB;", button.styleSheet())


del _Screen     # not a test itself

if __name__ == "__main__":
    unittest.main()
