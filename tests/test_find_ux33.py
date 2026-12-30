"""UX-33: a photo is found by its file name in the final check, the only screen with decisions."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.auto_shortlist import Amount
from app.core.models import Verdict
from app.ui.dialogs import ShortcutsHelpDialog
from app.ui.final_check_view import KEEPING, KEYS, SHOTS, FinalCheckView
from tests.test_final_check import _clusters, _library


class FindTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.photos = _library()
        self.view = self._loaded(self.photos)

    def _loaded(self, photos):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.load(photos, _clusters(photos), Amount.BALANCED, False)
        view.resize(1300, 800)
        view.show()
        self.addCleanup(view.close)
        self.app.processEvents()
        return view

    def _find(self, text):
        QTest.keyClick(self.view._list(), Qt.Key_F, Qt.ControlModifier)
        self.view._find_field.setText(text)
        self.view._find()

    def test_a_photo_in_another_list_is_found_marked_and_kept_in_sight(self):
        self.assertEqual(SHOTS, self.view._tab)
        self.assertTrue(self.view._find_box.isHidden())
        before = self.view._headline.text(), self.view._subline.text()
        self._find("LATER")     # small or capital letters are the same
        self.assertEqual(KEEPING, self.view._tab)
        self.assertEqual(["later"], self.view._list().selected_ids())
        self.assertEqual("1 photo found", self.view._find_note.text())
        # What was asked for changes no decision, and the numbers above speak of all photos.
        self.assertEqual(before, (self.view._headline.text(), self.view._subline.text()))
        QTest.keyClick(self.view._find_field, Qt.Key_Escape)
        self.assertTrue(self.view._find_box.isHidden())
        self.assertEqual(["later"], self.view._list().selected_ids())

    def test_a_shot_is_shown_with_the_others_of_its_moment(self):
        self._find("weak")
        self.assertEqual(SHOTS, self.view._tab)
        self.assertEqual({"best", "close", "weak"}, {p.id for p in self.view.shown_photos()})
        self.assertEqual(["weak"], self.view._list().selected_ids())
        self.assertEqual("1 photo found", self.view._find_note.text())

    def test_nothing_found_says_so_and_typing_again_goes_on(self):
        self._find("holiday")
        self.assertEqual("Nothing found", self.view._find_note.text())
        self.assertIs(self.view._empty, self.view._body.currentWidget())
        self.assertIn("in its name", self.view._empty.text())
        self._find("best")
        self.assertEqual("1 photo found", self.view._find_note.text())
        self._find("")
        self.assertEqual(3, len(self.view.shown_photos()))

    def test_typing_letters_decides_nothing_and_enter_goes_to_the_photo(self):
        QTest.keyClick(self.view._list(), Qt.Key_F, Qt.ControlModifier)
        verdicts = [p.verdict for p in self.photos]
        QTest.keyClicks(self.view._find_field, "weak 1ca")
        self.assertEqual("weak 1ca", self.view._find_field.text())
        self.assertEqual(verdicts, [p.verdict for p in self.photos])
        self.view._find_field.setText("weak")
        QTest.keyClick(self.view._find_field, Qt.Key_Return)
        self.assertTrue(self.view._list().hasFocus())
        QTest.keyClick(self.view._list(), Qt.Key_K)
        self.assertEqual(Verdict.KEEP, self.photos[2].verdict)

    def test_the_next_folder_starts_without_the_search(self):
        self._find("weak")
        photos = _library()
        self.view.load(photos, _clusters(photos), Amount.BALANCED, False)
        self.assertTrue(self.view._find_box.isHidden())
        self.assertEqual("", self.view._wanted)
        self.assertEqual("", self.view._find_field.text())

    def test_the_keys_can_be_looked_up(self):
        with patch.object(ShortcutsHelpDialog, "exec") as shown:
            QTest.keyClick(self.view._list(), Qt.Key_F1)
        shown.assert_called_once()
        self.assertIn("Ctrl+F", [keys for keys, _ in KEYS])

    def test_what_was_marked_for_the_recycle_bin_is_set_aside_instead(self):
        photos = _library()
        photos[3].verdict, photos[3].user_override = Verdict.DELETE, True
        view = self._loaded(photos)
        self.assertEqual(Verdict.ARCHIVE, photos[3].verdict)
        self.assertTrue(photos[3].user_override)
        self.assertNotIn(Verdict.DELETE, {p.verdict for p in view.get_all_photos()})


if __name__ == "__main__":
    unittest.main()
