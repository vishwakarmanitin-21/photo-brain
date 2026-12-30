"""ADOPT-02: the Microsoft Store package says what the Store expects."""
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build
import store_package

NS = {"f": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
      "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10"}


class StorePackageTests(unittest.TestCase):
    def test_version_follows_the_stores_rules(self):
        self.assertEqual(store_package.package_version("1.0.0"), ("1.0.0.0", False))
        self.assertEqual(store_package.package_version("1.4.2"), ("1.4.2.0", False))
        self.assertEqual(store_package.package_version("2.1"), ("2.1.0.0", False))
        self.assertEqual(store_package.package_version("0.12.0"), ("1.0.0.0", True))     # the first number can't be 0

    def test_manifest_has_the_reserved_identity(self):
        root = ET.fromstring(store_package.manifest("1.0.0.0").encode("utf-8"))
        identity = root.find("f:Identity", NS)
        self.assertEqual(identity.get("Name"), "NitinVishwakarma.PhotoBrainDesktop")
        self.assertEqual(identity.get("Publisher"), "CN=203A16BF-2689-4861-AAB3-497DD6F1B5D7")
        self.assertEqual(identity.get("Version"), "1.0.0.0")
        self.assertEqual(root.find("f:Properties/f:DisplayName", NS).text, "PhotoBrain Desktop")
        self.assertEqual(root.find("f:Properties/f:PublisherDisplayName", NS).text, "Nitin Vishwakarma")

    def test_every_logo_in_the_manifest_is_drawn(self):
        root = ET.fromstring(store_package.manifest("1.0.0.0").encode("utf-8"))
        look = root.find("f:Applications/f:Application/uap:VisualElements", NS)
        wanted = [root.find("f:Properties/f:Logo", NS).text, look.get("Square150x150Logo"), look.get("Square44x44Logo")]
        files = store_package.logo_files()
        for path in wanted:
            name = path.split("\\")[-1].removesuffix(".png")
            self.assertIn(f"{name}.scale-100.png", files)
            self.assertIn(f"{name}.scale-200.png", files)
        self.assertEqual(files["Square44x44Logo.targetsize-32_altform-unplated.png"], 32)

    def test_no_store_package_with_what_is_only_for_this_pc(self):
        with tempfile.TemporaryDirectory() as folder:
            open(os.path.join(folder, "face_recognition_sface_2021dec.onnx"), "w").close()
            with patch.multiple(build, OUTPUT_DIR=folder), patch.object(store_package, "make") as make:
                with self.assertRaises(SystemExit):
                    build.make_store_package()
            make.assert_not_called()


if __name__ == "__main__":
    unittest.main()
