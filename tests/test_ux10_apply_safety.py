import unittest

from app.ui.main_window import _friendly_error


class FriendlyErrorTests(unittest.TestCase):
    """UX-10: raw WinError text must not surface to users."""

    def test_permission_error(self):
        msg = _friendly_error(PermissionError("[WinError 32] used by another process"))
        self.assertNotIn("WinError", msg)
        self.assertIn("another program", msg)

    def test_file_not_found(self):
        msg = _friendly_error(FileNotFoundError("[WinError 2] not found"))
        self.assertNotIn("WinError", msg)

    def test_generic_oserror_with_winerror_hidden(self):
        e = OSError("boom")
        e.winerror = 5
        self.assertNotIn("boom", _friendly_error(e))

    def test_plain_exception_passes_through(self):
        self.assertEqual("something specific",
                         _friendly_error(ValueError("something specific")))


if __name__ == "__main__":
    unittest.main()
