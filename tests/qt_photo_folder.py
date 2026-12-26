"""A temporary photo folder for tests whose windows load photos in the background.

Compare, the full-size viewer and the label window decode photos on Qt's shared
thread pool. If a test ends while one is still open, Windows refuses to delete
it (WinError 32) and the test errors at random — more often on a slow machine,
which is how GitHub's runners failed on 2026-10-10/11 while local runs passed.
"""
import contextlib
import tempfile

from PySide6.QtCore import QThreadPool


@contextlib.contextmanager
def photo_folder():
    """Like tempfile.TemporaryDirectory(), but lets background loads finish
    before deleting the folder."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            yield folder
        finally:
            QThreadPool.globalInstance().waitForDone(10000)
