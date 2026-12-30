"""ADOPT-04: what goes to others carries its licences, and nothing that is only for this PC."""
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

    def test_no_zip_with_what_is_only_for_this_pc(self):
        with tempfile.TemporaryDirectory() as folder:
            output, archive = os.path.join(folder, "PhotoBrain"), os.path.join(folder, "PhotoBrain.zip")
            os.makedirs(output)
            with patch.multiple(build, OUTPUT_DIR=output, DIST_DIR=folder, ZIP_PATH=archive), patch("builtins.print"):
                private = os.path.join(output, "face_recognition_sface_2021dec.onnx")
                open(private, "w").close()
                build.make_zip()
                self.assertFalse(os.path.exists(archive))
                os.remove(private)
                build.make_zip()
                self.assertTrue(os.path.exists(archive))

    def test_the_privacy_page_says_what_signing_and_the_store_ask_for(self):
        with open(os.path.join(ROOT, "PRIVACY.md"), encoding="utf-8") as file:
            text = file.read()
        self.assertIn("will not transfer any information to other networked systems", text)
        self.assertIn("people.db", text)


if __name__ == "__main__":
    unittest.main()
