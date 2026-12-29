"""SAFE-13: finding faces must not contact anyone."""
import os
import re
import sys
import unittest

import numpy as np

from app.core import faces, offline

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")


@unittest.skipUnless(sys.platform == "win32", "PhotoBrain is a Windows app")
class OfflineTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        faces.cleanup()

    def _library(self):
        from mediapipe.tasks.python.core import mediapipe_c_bindings
        return mediapipe_c_bindings.load_raw_library()

    def test_the_face_library_cannot_reach_the_internet(self):
        faces.find_faces(np.full((300, 400, 3), 128, np.uint8))
        library = self._library()
        # If a new version connects some other way, this list changes: look again then.
        self.assertEqual(
            {"HttpAddRequestHeadersA", "HttpOpenRequestA", "HttpQueryInfoA", "HttpSendRequestA", "InternetCloseHandle",
             "InternetConnectA", "InternetOpenA", "InternetReadFile", "InternetSetOptionA"},
            set(offline.internet_links(library)))
        self.assertTrue(offline.is_cut_off(library))

    def test_closing_the_finder_still_works(self):
        faces.find_faces(np.full((300, 400, 3), 128, np.uint8))
        faces.cleanup()
        self.assertEqual([], faces.find_faces(np.full((300, 400, 3), 128, np.uint8)))

    def test_nothing_else_loads_the_library_directly(self):
        found = []
        for folder, _, names in os.walk(APP):
            for name in names:
                if name.endswith(".py") and name != "offline.py":
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        if re.search(r"^\s*(import|from) mediapipe", f.read(), re.M):
                            found.append(name)
        self.assertEqual([], found)


if __name__ == "__main__":
    unittest.main()
