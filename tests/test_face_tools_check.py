"""A PC or package that can't read faces must say so, not look like photos without people (TEST-06)."""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tests.private_profile  # noqa: F401  (keeps the real family list out of the tests)

from PySide6.QtWidgets import QApplication, QMessageBox

from app import main as app_main
from app.core import faces
from app.ui.main_window import MainWindow
from app.workers.scan_worker import ScanWorker

_BROKEN = mock.patch.object(faces, "load_mediapipe", side_effect=ModuleNotFoundError("No module named 'matplotlib'"))


class TestFaceToolsCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        faces.cleanup()
        self.addCleanup(faces.cleanup)

    def test_working_tools_pass(self):
        self.assertEqual(0, app_main.check())
        self.assertTrue(ScanWorker._check_face_tools())

    def test_missing_part_is_noticed(self):
        with _BROKEN:
            self.assertEqual(1, app_main.check())
            with self.assertLogs("photobrain.scan_worker", "ERROR"):
                self.assertFalse(ScanWorker._check_face_tools())

    def test_user_is_told_once_the_result_is_shown(self):
        for can_read, times in ((True, 0), (False, 1)):
            window = MainWindow()
            self.addCleanup(window.deleteLater)
            window.scan_worker = mock.Mock(can_read_faces=can_read)
            window.scan_worker.isRunning.return_value = False
            with mock.patch.object(window, "_show_safely"), mock.patch.object(QMessageBox, "warning") as warning:
                window._on_scan_finished()
            self.assertEqual(times, warning.call_count)


if __name__ == "__main__":
    unittest.main()
