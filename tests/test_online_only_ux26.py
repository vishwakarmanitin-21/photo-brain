"""UX-26: photos that are only online are announced, and downloaded only after a yes."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from app.ui import setup_view
from app.ui.setup_view import SetupView, _FolderCountWorker
from app.util import cloud_files

ONLINE = 0x400000


class OnlineOnlyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _view(self, online=2, size=3_000_000_000, free=10_000_000_000):
        view = SetupView()
        self.addCleanup(view.deleteLater)
        view._folder_path = tempfile.gettempdir()
        view._on_online_only(online, size)
        view._on_count_done(5)
        disk = patch.object(setup_view.shutil, "disk_usage", return_value=SimpleNamespace(free=free))
        disk.start()
        self.addCleanup(disk.stop)
        self.started = []
        view.scan_requested.connect(self.started.append)
        return view

    def _scan(self, view, press):
        """Start a scan and press the button with this text in the question, if it comes."""
        self.asked = []

        def answer(box):
            self.asked.append(box.text() + " " + box.informativeText())
            self.enabled = {b.text(): b.isEnabled() for b in box.buttons()}
            box.clickedButton = lambda: next(b for b in box.buttons() if b.text() == press)
        with patch.object(QMessageBox, "exec", answer):
            view._on_scan()

    def test_attributes_tell_without_opening_the_file(self):
        for attributes, expected in ((0x20, None), (0x20 | ONLINE, 7), (0x40000, 7), (0x1000, 7)):
            info = SimpleNamespace(st_file_attributes=attributes, st_size=7)
            with patch.object(cloud_files, "os", SimpleNamespace(stat=lambda path: info)):   # nothing else to call
                self.assertEqual(expected, cloud_files.download_size("x.jpg"))
        self.assertIsNone(cloud_files.download_size("C:/no/such/file.jpg"))

    def test_the_counter_adds_up_what_is_online(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("a.jpg", "b.jpg", "c.jpg", "note.txt"):
                with open(os.path.join(folder, name), "wb") as f:
                    f.write(b"x")
            worker, found = _FolderCountWorker(folder), []
            worker.online_only.connect(lambda count, size: found.append((count, size)))
            with patch.object(setup_view, "download_size",
                              side_effect=lambda p: None if p.endswith("a.jpg") else 3_000_000_000):
                worker.run()
            self.assertEqual([(2, 6_000_000_000)], found)      # more than fits in 32 bits

    def test_it_says_so_and_asks_once(self):
        view = self._view()
        self.assertIn("2 of them (3.0 GB) are only online", view._count_label.text())
        self._scan(view, "Cancel")
        self.assertEqual([], self.started)
        self.assertIn("download 2 photos (3.0 GB)", self.asked[0])
        self.assertIn("10.0 GB free", self.asked[0])
        self._scan(view, "Download and continue")
        self.assertEqual(1, len(self.started))

    def test_what_does_not_fit_cannot_be_started(self):
        view = self._view(size=20_000_000_000)
        self._scan(view, "Cancel")
        self.assertFalse(self.enabled["Download and continue"])
        self.assertIn("won't all fit", self.asked[0])

    def test_photos_on_this_pc_start_at_once(self):
        view = self._view(online=0, size=0)
        self.assertEqual("5 photos found", view._count_label.text())
        self._scan(view, "Cancel")
        self.assertEqual([], self.asked)
        self.assertEqual(1, len(self.started))


if __name__ == "__main__":
    unittest.main()
