import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests import private_profile  # noqa: F401  (never the user's real family)
from PySide6.QtWidgets import QApplication

from app.ui.main_window import MainWindow


class ThumbWorkerHygieneTests(unittest.TestCase):
    """UX-04: a new thumbnail run must stop the previous one."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_start_thumb_worker_stops_running_previous(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        window.thumb_cache = MagicMock()
        prev = MagicMock()
        prev.isRunning.return_value = True
        window.thumb_worker = prev

        with patch("app.ui.main_window.ThumbWorker") as WorkerCls:
            WorkerCls.return_value.thumb_ready = MagicMock()
            window._start_thumb_worker([])

        prev.cancel.assert_called_once()
        prev.wait.assert_called_once()
        WorkerCls.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
