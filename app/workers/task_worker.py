"""Runs one piece of work off the UI thread and reports its progress."""
from typing import Any, Callable, Optional

from PySide6.QtCore import QThread, Signal


class TaskWorker(QThread):
    """`task(report)` runs in the background; `report(done, total)` moves the bar.

    The result, or the exception it ended with, is kept for whoever started it.
    """
    progress_updated = Signal(int, int)

    def __init__(self, task: Callable[[Callable[[int, int], None]], Any], parent=None):
        super().__init__(parent)
        self._task = task
        self.result: Any = None
        self.error: Optional[Exception] = None

    def run(self):
        try:
            self.result = self._task(self.progress_updated.emit)
        except Exception as e:      # handed to the caller, which logs and explains it
            self.error = e
