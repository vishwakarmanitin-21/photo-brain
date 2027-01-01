"""UX-39: a date on the screen always has its year."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.core.models import Photo
from app.ui.photo_grid import PhotoGrid
from app.ui.taken import day_text, taken_text


def _photo(when):
    return Photo(id="p", filepath="C:/x/p.jpg", filename="p.jpg", file_size=1, exif_datetime=when)


class TakenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_day_month_year_and_time(self):
        self.assertEqual("5 Nov 2026, 09:07", taken_text(_photo("2026-11-05T09:07:30")))
        self.assertEqual("25 Dec 2019", day_text(_photo("2019-12-25T23:59:00")))

    def test_says_nothing_about_a_photo_without_a_date(self):
        for when in (None, "", "not a date"):
            self.assertEqual("", taken_text(_photo(when)))
            self.assertEqual("", day_text(_photo(when)))

    def test_a_small_tile_drops_the_time_never_the_year(self):
        grid = PhotoGrid(lambda photo: "why")
        self.addCleanup(grid.deleteLater)
        photo = _photo("2026-11-30T10:00:00")
        tiles = grid._tiles
        full, day = (tiles._small_metrics.horizontalAdvance(text(photo)) for text in (taken_text, day_text))
        self.assertEqual("30 Nov 2026, 10:00", tiles.when_text(photo, full))
        self.assertEqual("30 Nov 2026", tiles.when_text(photo, full - 1))
        self.assertEqual("30 Nov 2026", tiles.when_text(photo, day))

    def test_pointing_at_a_tile_tells_the_whole_date(self):
        grid = PhotoGrid(lambda photo: "why")
        self.addCleanup(grid.deleteLater)
        grid.set_photos([_photo("2026-11-30T10:00:00")])
        self.assertEqual("p.jpg\n30 Nov 2026, 10:00\nwhy", grid._model.index(0).data(Qt.ToolTipRole))


if __name__ == "__main__":
    unittest.main()
