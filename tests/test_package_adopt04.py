"""ADOPT-04: what goes to others carries its licences, and nothing that is only for this PC."""
import hashlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build
import licenses


class PackageTests(unittest.TestCase):
    def test_every_part_has_its_licence(self):
        text = licenses.collect()
        for part in ("PySide6 6", "mediapipe 0", "opencv-contrib-python", "numpy 2", "scipy 1", "pillow_heif", "Send2Trash",
                     "ImageHash", "Python 3", "GNU GPL version 3", "GNU LGPL version 3", "GNU LGPL version 2.1", "x265"):
            self.assertIn(part, text)
        self.assertNotIn("Qt Commercial", text)

    def test_a_part_without_a_licence_stops_the_build(self):
        with patch.object(licenses, "_texts_of", return_value=[]), self.assertRaises(SystemExit) as stopped:
            licenses.collect()
        self.assertIn("no licence text", str(stopped.exception))

    def test_the_file_that_tells_people_apart_goes_along_with_its_source(self):
        text = licenses.collect()
        self.assertIn("face_recognition_sface_2021dec.onnx", text)
        self.assertIn("opencv_zoo", text)
        self.assertIn("Apache License", text.split("mediapipe 0")[1])
        with open(os.path.join(ROOT, "assets", "models", "face_recognition_sface_2021dec.onnx"), "rb") as file:
            self.assertEqual("0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
                             hashlib.sha256(file.read()).hexdigest())     # unchanged, as the OpenCV Zoo publishes it

    def test_a_build_without_it_stops(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("PhotoBrain.exe", "libmediapipe.dll"):
                open(os.path.join(folder, name), "w").close()
            with patch.multiple(build, OUTPUT_DIR=folder), patch("builtins.print") as said, self.assertRaises(SystemExit):
                build.verify()
        self.assertIn("tells people apart", said.call_args[0][0])

    def test_the_privacy_page_says_what_signing_and_the_store_ask_for(self):
        with open(os.path.join(ROOT, "PRIVACY.md"), encoding="utf-8") as file:
            text = file.read()
        self.assertIn("will not transfer any information to other networked systems", text)
        self.assertIn("people.db", text)


if __name__ == "__main__":
    unittest.main()
