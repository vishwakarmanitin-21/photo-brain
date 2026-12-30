import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.ui.dialogs import SettingsDialog


class SettingsPresetTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_face_confidence_round_trips(self):
        d = SettingsDialog(face_min_confidence=0.7)
        self.addCleanup(d.deleteLater)
        self.assertEqual(70, d._face_conf_spin.value())
        self.assertAlmostEqual(0.7, d.face_min_confidence())

    def test_face_confidence_disabled_with_detection_off(self):
        d = SettingsDialog(face_detection_enabled=False)
        self.addCleanup(d.deleteLater)
        self.assertFalse(d._face_conf_spin.isEnabled())

    def test_the_log_folder_can_be_opened_once_there_is_one(self):
        without = SettingsDialog()
        self.addCleanup(without.deleteLater)
        self.assertFalse(without._log_btn.isEnabled())
        with tempfile.TemporaryDirectory() as folder, patch("app.ui.dialogs.QDesktopServices.openUrl") as opened:
            d = SettingsDialog(source_folder=folder)
            self.addCleanup(d.deleteLater)
            d._log_btn.click()
            self.assertTrue(opened.call_args.args[0].toLocalFile().endswith(".photobrain/logs"))
            self.assertTrue(os.path.isdir(opened.call_args.args[0].toLocalFile()))


if __name__ == "__main__":
    unittest.main()
