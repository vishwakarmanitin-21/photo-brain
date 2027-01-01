import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QUrl, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui.setup_view import SetupView


class FolderWindowTests(unittest.TestCase):
    """UX-37: the folder window never opens in the working folder, System32 for a Store app."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _opens_in(self, chosen=""):
        view = SetupView()
        self.addCleanup(view.deleteLater)
        view._folder_path = chosen
        with patch("app.ui.setup_view.QFileDialog.getExistingDirectory", return_value="") as window:
            view._on_browse()
        return window.call_args.args[2]

    def test_it_opens_in_the_pictures_the_first_time(self):
        with tempfile.TemporaryDirectory() as pictures, \
                patch("app.ui.setup_view.pictures_folder", return_value=pictures):
            self.assertEqual(pictures, self._opens_in())

    def test_it_opens_in_the_folder_in_the_box(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(folder, self._opens_in(folder))

    def test_without_either_it_opens_in_the_home_folder(self):
        with patch("app.ui.setup_view.pictures_folder", return_value="Z:/not/there"):
            self.assertEqual(os.path.expanduser("~"), self._opens_in("Z:/gone"))


class PastedFolderTests(unittest.TestCase):
    """UX-31: a pasted folder is taken without Enter."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = SetupView()
        self.addCleanup(self.view.deleteLater)
        self.addCleanup(self.view._stop_count)
        self.view._typing_pause.setInterval(10)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.normpath(folder.name)
        with open(os.path.join(self.folder, "a.jpg"), "wb") as f:
            f.write(b"x")

    def _paste(self, text):
        self.view._path_edit.setText(text)
        for _ in range(100):
            QTest.qWait(10)
            if self.view._scan_btn.isEnabled():
                return

    def test_a_pasted_folder_can_be_scanned_at_once(self):
        self._paste(self.folder)
        self.assertTrue(self.view._scan_btn.isEnabled())
        self.assertEqual(self.view._folder_path, self.folder)

    def test_a_folder_still_being_typed_is_not_rewritten(self):
        self._paste(self.folder + os.sep)
        self.assertEqual(self.view._path_edit.text(), self.folder + os.sep)
        self.assertEqual(self.view._folder_path, self.folder)

    def test_the_first_click_counts_however_the_folder_is_spelled(self):
        # UX-40: the click takes the focus from the box; the folder must not be counted again then.
        for text in (self.folder + os.sep, self.folder.replace(os.sep, "/"), f'"{self.folder}"'):
            self._paste(text)
            self.view._path_edit.editingFinished.emit()
            self.assertTrue(self.view._scan_btn.isEnabled(), text)

    def test_half_a_path_and_a_whole_drive_wait(self):
        for text in (self.folder + "_not_there", os.path.splitdrive(self.folder)[0] + os.sep, "\\\\pc\\photos", "photos"):
            self.view._path_edit.setText(text)
            QTest.qWait(40)
            self.assertEqual(self.view._folder_path, "", text)
            self.assertEqual(self.view._count_label.text(), "", text)


class SetupViewFolderInputTests(unittest.TestCase):
    """UX-11: folder can come from typing/pasting or drag-drop, not just Browse.
       UX-15: first-run guidance is present on the home screen."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self):
        v = SetupView()
        self.addCleanup(v.deleteLater)
        return v

    def test_typed_valid_path_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            v = self._view()
            v._path_edit.setText(folder)
            v._on_path_typed()
            self.assertEqual(os.path.normpath(folder), v.selected_folder())
            v._stop_count()

    def test_typed_invalid_path_is_rejected(self):
        v = self._view()
        v._path_edit.setText("C:/definitely/not/here/xyz")
        v._on_path_typed()
        self.assertEqual("", v.selected_folder())
        self.assertFalse(v._scan_btn.isEnabled())

    def test_quotes_are_stripped_from_pasted_path(self):
        with tempfile.TemporaryDirectory() as folder:
            v = self._view()
            v._path_edit.setText(f'"{folder}"')
            v._on_path_typed()
            self.assertEqual(os.path.normpath(folder), v.selected_folder())
            v._stop_count()

    def test_drop_of_folder_sets_it(self):
        with tempfile.TemporaryDirectory() as folder:
            v = self._view()
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(folder)])
            event = QDropEvent(QPointF(1, 1), Qt.CopyAction, mime,
                               Qt.LeftButton, Qt.NoModifier)
            v.dropEvent(event)
            self.assertEqual(os.path.normpath(folder), v.selected_folder())
            v._stop_count()

    def test_accepts_drops(self):
        self.assertTrue(self._view().acceptDrops())


if __name__ == "__main__":
    unittest.main()
