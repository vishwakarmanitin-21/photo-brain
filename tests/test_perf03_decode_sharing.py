import unittest
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import numpy as np

from app.core import faces


class DecodeOnceTests(unittest.TestCase):
    """PERF-03: the face phase must decode each photo once and reuse the
    RGB array, and the faces found in it, for expression analysis."""

    def test_analyze_photo_decodes_once_and_shares_rgb(self):
        fake_bgr = np.zeros((120, 160, 3), dtype=np.uint8)
        seen = {}

        found = [faces.FaceBox(10, 10, 40, 40, 0.9, True),
                 faces.FaceBox(90, 10, 40, 40, 0.9, False)]

        neutral = [SimpleNamespace(category_name=name, score=0.0) for name in (
            "eyeBlinkLeft", "eyeBlinkRight", "mouthSmileLeft", "mouthSmileRight", "eyeSquintLeft", "eyeSquintRight",
            "mouthFrownLeft", "mouthFrownRight", "jawOpen", "mouthFunnel", "browDownLeft", "browDownRight")]

        def _fake_find(rgb):
            seen["detect_rgb"] = rgb
            return found

        def _fake_read(rgb, boxes):
            seen["expr_rgb"] = rgb
            seen["expr_boxes"] = boxes
            return [(neutral, None), None]

        with patch("app.core.faces.read_image",
                   return_value=fake_bgr) as mock_read, \
             patch("app.core.faces.find_faces", side_effect=_fake_find), \
             patch("app.core.faces._read_features", side_effect=_fake_read):
            result = faces.analyze_photo("C:/x/a.jpg")

        # Decoded exactly once.
        self.assertEqual(1, mock_read.call_count)
        # Both stages received a (non-None) RGB array — the SAME one.
        self.assertIsNotNone(seen["detect_rgb"])
        self.assertIs(seen["detect_rgb"], seen["expr_rgb"])
        # The faces found are handed on, not searched for a second time.
        self.assertEqual(found, seen["expr_boxes"])
        # And the scores flowed through.
        self.assertEqual(2, result["face_count"])
        self.assertEqual(1.0, result["eyes_open"])
        # Each face is recorded; one whose features can't be read says so.
        self.assertEqual([1.0, None], [f.eyes_open for f in result["faces"]])
        first = result["faces"][0]
        self.assertEqual((0.0625, 0.0833, 0.25, 0.3333), (first.x, first.y, first.width, first.height))

    def test_no_expression_decode_when_no_faces(self):
        fake_bgr = np.zeros((100, 100, 3), dtype=np.uint8)
        with patch("app.core.faces.read_image",
                   return_value=fake_bgr) as mock_read, \
             patch("app.core.faces.find_faces", return_value=[]), \
             patch("app.core.faces._read_features") as mock_expr:
            result = faces.analyze_photo("C:/x/a.jpg")
        mock_expr.assert_not_called()          # skipped when no faces
        self.assertEqual(1, mock_read.call_count)
        self.assertEqual(0, result["face_count"])

    def test_unreadable_photo_returns_zeros_without_detection(self):
        with patch("app.core.faces.read_image", return_value=None), \
             patch("app.core.faces.find_faces") as mock_detect:
            result = faces.analyze_photo("C:/x/missing.jpg")
        mock_detect.assert_not_called()
        self.assertEqual(0, result["face_count"])
        self.assertEqual("none", result["face_distance"])

    def test_detect_faces_with_rgb_skips_read(self):
        rgb = np.zeros((80, 80, 3), dtype=np.uint8)
        with patch("app.core.faces.read_image",
                   side_effect=AssertionError("should not decode")), \
             patch("app.core.faces._get_detector", return_value=MagicMock()), \
             patch("app.core.faces._detect_region", return_value=[]):
            # rgb supplied → no read_image; no faces → clean zero result.
            self.assertEqual((0, 0.0, "none", 0.0),
                             faces.detect_faces("C:/x/a.jpg", rgb=rgb))


if __name__ == "__main__":
    unittest.main()
