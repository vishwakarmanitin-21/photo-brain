"""Runs one piece of work off the UI thread and reports its progress."""
from typing import Any, Callable, Optional

from PySide6.QtCore import QThread, Signal


class TaskStopped(Exception):
    """The user stopped the work. What was finished until then stays."""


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
        self._stop = False

    def stop(self):
        """End the work at its next step."""
        self._stop = True

    def _report(self, done: int, total: int):
        if self._stop:
            raise TaskStopped
        self.progress_updated.emit(done, total)

    def run(self):
        try:
            self.result = self._task(self._report)
        except Exception as e:      # handed to the caller, which logs and explains it
            self.error = e
