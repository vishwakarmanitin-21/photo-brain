import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from app.core.models import Photo, Verdict
from app.ui.main_window import _verdict_bytes
from app.ui.dialogs import ApplyConfirmDialog


def _p(verdict, size):
    return Photo(id="x", filepath="a.jpg", filename="a.jpg", file_size=size,
                 verdict=verdict)


class VerdictBytesTests(unittest.TestCase):
    def test_sums_by_verdict(self):
        photos = [
            _p(Verdict.KEEP, 100), _p(Verdict.KEEP, 50),
            _p(Verdict.ARCHIVE, 200),
            _p(Verdict.REVIEW, 999),  # not counted
        ]
        self.assertEqual((150, 200), _verdict_bytes(photos))


class ApplyDialogSavingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _text(self, dlg):
        return " ".join(w.text() for w in dlg.findChildren(QLabel) if w.text())

    def test_archive_only_is_set_aside_not_freed(self):
        dlg = ApplyConfirmDialog(
            keep=0, archive=2, review=0,
            archive_bytes=5 * 1024 * 1024,
        )
        self.addCleanup(dlg.deleteLater)
        text = self._text(dlg)
        self.assertIn("Set aside: 2 photos (5.0 MB)", text)
        self.assertIn("Nothing is deleted", text)

    def test_no_sizes_when_zero(self):
        dlg = ApplyConfirmDialog(keep=1, archive=0, review=0)
        self.addCleanup(dlg.deleteLater)
        text = self._text(dlg)
        self.assertNotIn("MB", text)
        self.assertNotIn("Set aside", text)


if __name__ == "__main__":
    unittest.main()
