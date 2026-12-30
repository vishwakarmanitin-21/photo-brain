"""FEAT-11: screenshots, documents and graphics are listed apart and get their own folder."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import NOT_FAMILY, Amount, suggest
from app.core.clutter import DOCUMENT, SCREENSHOT, clutter_certainty
from app.core.family import FamilyMatch
from app.core.file_ops import FileOperator
from app.core.models import Photo, Verdict
from app.core.pipeline import AnalysisOptions, analyze
from app.core.scanner import collect_files
from app.core.session_store import SessionStore
from app.ui.dialogs import ApplyConfirmDialog
from app.ui.final_check_view import CLUTTER, ASIDE, KEEPING, FinalCheckView

_app = QApplication.instance() or QApplication([])


def _page(paper=(250, 250, 248), ink=(20, 20, 25)):
    page = Image.new("RGB", (900, 1200), paper)
    draw = ImageDraw.Draw(page)
    for line in range(40):
        for word in range(9):
            draw.text((60 + word * 90, 60 + line * 27), "Invoice"[: 3 + (line + word) % 5], fill=ink, font_size=20)
    return page


def _scenery():
    """Soft shapes with grain, like a photo."""
    rng = np.random.default_rng(4)
    blobs = Image.fromarray(rng.integers(0, 255, (14, 10, 3), dtype=np.uint8)).resize((900, 1200), Image.BICUBIC)
    grain = np.asarray(blobs.filter(ImageFilter.GaussianBlur(3)), np.int16) + rng.normal(0, 5, (1200, 900, 3)).astype(np.int16)
    return Image.fromarray(np.clip(grain, 0, 255).astype(np.uint8))


def _photo(name, clutter=0.0, **fields):
    defaults = dict(sharpness=80.0, brightness=120.0, quality_score=0.6, sha256=name, cluster_id=f"c-{name}")
    return Photo(id=name, filepath=f"C:/x/{name}.jpg", filename=f"{name}.jpg", file_size=1000, clutter=clutter,
                 **(defaults | fields))


class RecognisingTests(unittest.TestCase):
    def certainty(self, picture, name="IMG-20240101-WA0001.jpg", from_camera=False):
        return clutter_certainty(name, np.asarray(picture), from_camera)

    def test_page_and_dark_screen_are_not_photos(self):
        self.assertGreater(self.certainty(_page()), 1)
        self.assertGreater(self.certainty(_page((18, 18, 20), (235, 235, 235))), 1)

    def test_scenery_is_a_photo(self):
        self.assertEqual(0, self.certainty(_scenery()))

    def test_people_against_the_night_are_a_photo(self):
        night = Image.new("RGB", (900, 1200), (4, 4, 6))
        night.paste(_scenery().resize((300, 500)), (300, 500))
        self.assertEqual(0, self.certainty(night))

    def test_a_screenshot_is_one_by_its_name(self):
        self.assertGreater(self.certainty(_scenery(), "Screenshot_20240101-101010.jpg"), 0)
        self.assertEqual(0, self.certainty(_scenery(), "Sunscreen shop.jpg"))

    def test_a_camera_photo_needs_plainer_signs(self):
        page = _page()
        self.assertLess(self.certainty(page, from_camera=True), self.certainty(page))

    def test_tiny_pictures(self):
        self.assertEqual(0, self.certainty(Image.new("RGB", (9, 9), "white")))


class DecidingTests(unittest.TestCase):
    def test_it_is_set_aside_as_what_it_is(self):
        found = suggest([_photo("bill", 2.0), _photo("Screenshot_1", 0.01), _photo("beach")])
        self.assertEqual([DOCUMENT, SCREENSHOT], [found[i].reason for i in ("bill", "Screenshot_1")])
        self.assertTrue(found["bill"].clutter and found["bill"].verdict == Verdict.ARCHIVE)
        self.assertEqual((Verdict.KEEP, False), (found["beach"].verdict, found["beach"].clutter))

    def test_it_never_replaces_a_photo(self):
        when = dict(phash="0" * 16, exif_datetime="2026-11-30T10:00:00", cluster_id="same")
        found = suggest([_photo("slide", 1.0, **when), _photo("talk", **(when | {"quality_score": 0.5}))])
        self.assertEqual(Verdict.KEEP, found["talk"].verdict)

    def test_a_card_with_the_family_on_it_is_a_photo(self):
        cards = [_photo("card", 1.0), _photo("perhaps", 1.0), _photo("Screenshot_2", 1.0), _photo("strangers")]
        family = {"card": FamilyMatch(True), "perhaps": FamilyMatch(False), "Screenshot_2": FamilyMatch(True)}
        found = suggest(cards, family=family)
        self.assertEqual(Verdict.KEEP, found["card"].verdict)
        self.assertTrue(found["perhaps"].clutter and found["Screenshot_2"].clutter)
        self.assertEqual(NOT_FAMILY, found["strangers"].reason)


class ScanAndSortTests(unittest.TestCase):
    def test_from_folder_to_folder_and_back(self):
        with tempfile.TemporaryDirectory() as folder:
            _page().save(os.path.join(folder, "scan.jpg"))
            _scenery().save(os.path.join(folder, "beach.jpg"))
            photos = analyze(collect_files(folder), AnalysisOptions(face_detection_enabled=False)).photos
            by_name = {p.filename: p for p in photos}
            self.assertGreater(by_name["scan.jpg"].clutter, 0)
            self.assertEqual(0, by_name["beach.jpg"].clutter)
            store = SessionStore(os.path.join(folder, "s.db"))
            try:
                store.create_session("s", folder)
                store.insert_photos_batch("s", photos)
                store.update_photos_batch(photos)
                saved = {p.id: p.clutter for p in store.get_photos_by_session("s")}
                self.assertEqual({p.id: p.clutter for p in photos}, saved)
                for photo in photos:
                    photo.verdict = suggest(photos)[photo.id].verdict
                operator = FileOperator(folder, store, "s")
                self.assertEqual((2, 0), operator.apply_verdicts(photos))
                self.assertTrue(os.path.isfile(os.path.join(folder, "06_NOT_PHOTOS", "scan.jpg")))
                self.assertEqual([], collect_files(folder))     # sorted ones are not scanned again
                self.assertEqual((2, 0), operator.undo_last_apply())
                self.assertTrue(os.path.isfile(os.path.join(folder, "scan.jpg")))
            finally:
                store.close()


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.view = FinalCheckView()
        self.addCleanup(self.view.deleteLater)

    def load(self, *photos):
        self.view.load(list(photos), [], Amount.BALANCED, can_undo=False)

    def test_they_have_a_list_of_their_own_least_certain_first(self):
        self.load(_photo("beach"), _photo("bill", 3.0), _photo("card", 0.2))
        self.assertEqual(CLUTTER, self.view._tab)       # nothing else needs a look
        self.assertEqual(["card", "bill"], [p.id for p in self.view.shown_photos()])
        self.assertFalse(self.view._tab_buttons[CLUTTER].isHidden())
        self.assertEqual("Not photos  2", self.view._tab_buttons[CLUTTER].text())
        self.assertEqual("Others set aside  0", self.view._tab_buttons[ASIDE].text())
        self.assertIn("2 set aside", self.view._subline.text())

    def test_keeping_one_moves_it_to_the_kept(self):
        self.load(_photo("beach"), _photo("bill", 3.0))
        self.view._decide(["bill"], Verdict.KEEP)
        self.assertEqual("Not photos  0", self.view._tab_buttons[CLUTTER].text())
        self.assertFalse(self.view._tab_buttons[CLUTTER].isHidden())    # so it can be undone here
        self.view._show_tab(KEEPING)
        self.assertEqual({"beach", "bill"}, {p.id for p in self.view.shown_photos()})

    def test_no_list_without_any(self):
        self.load(_photo("beach"), _photo("pocket", brightness=5.0, sharpness=1.0, quality_score=0.05))
        self.assertTrue(self.view._tab_buttons[CLUTTER].isHidden())
        self.assertEqual(ASIDE, self.view._tab)     # the dark one is the only shot of its moment: worth a look

    def test_the_question_before_sorting_says_where_they_go(self):
        def words(**counts):
            dialog = ApplyConfirmDialog(3, 5, 0, 0, **counts)
            self.addCleanup(dialog.deleteLater)
            return " ".join(label.text() for label in dialog.findChildren(type(self.view._headline)))
        self.assertIn("2 of them are screenshots, documents and graphics: those go to 06_NOT_PHOTOS", words(not_photos=2))
        self.assertNotIn("06_NOT_PHOTOS", words())


if __name__ == "__main__":
    unittest.main()
