import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.pipeline import PHASE_COPIES, PHASE_FACES, PHASE_FIND, PHASE_FOCUS, PHASE_SHARE
from app.ui.scan_view import ScanView, time_left_text


class ScanProgressTests(unittest.TestCase):
    """UX-09: one bar for the whole scan that never goes backwards, at a pace
    set by how long each step takes, with a plain 'Step N of M' line."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, with_faces=True):
        v = ScanView()
        self.addCleanup(v.deleteLater)
        v.reset(with_faces=with_faces)
        return v

    def test_step_is_named_and_numbered(self):
        v = self._view()
        v.update_phase(PHASE_FIND)
        v.update_phase(PHASE_COPIES)
        self.assertEqual("Step 2 of 8: Looking for exact copies", v._phase_label.text())

    def test_no_face_step_when_faces_are_off(self):
        v = self._view(with_faces=False)
        v.update_phase(PHASE_FOCUS)
        self.assertIn("of 7", v._phase_label.text())

    def test_bar_never_goes_backwards_and_ends_full(self):
        for with_faces in (True, False):
            v = self._view(with_faces)
            values = []
            for phase in PHASE_SHARE:
                if phase == PHASE_FACES and not with_faces:
                    continue
                v.update_phase(phase)
                for current in (0, 5, 10):
                    v.update_progress("x", current, 10)
                    values.append(v._progress.value())
            self.assertEqual(sorted(values), values)
            self.assertAlmostEqual(1.0, v.share_done())

    def test_slow_step_takes_most_of_the_bar(self):
        v = self._view()
        v.update_phase(PHASE_FACES)
        before = v.share_done()
        v.update_progress("x", 10, 10)
        self.assertGreater(v.share_done() - before, 0.5)

    def test_time_left(self):
        self.assertIn("Working out", time_left_text(2, 0.5))
        self.assertIn("Working out", time_left_text(60, 0.01))
        self.assertEqual("Less than a minute left", time_left_text(60, 0.7))
        self.assertEqual("About 1 minute left", time_left_text(60, 0.5))
        self.assertEqual("About 9 minutes left", time_left_text(60, 0.1))
        self.assertEqual("About 1.6 hours left", time_left_text(300, 0.05))


if __name__ == "__main__":
    unittest.main()
