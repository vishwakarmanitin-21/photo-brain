import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import faces
from app.core.faces import (
    set_min_confidence, get_min_confidence, DEFAULT_FACE_MIN_CONFIDENCE,
)


class ConfidenceThresholdTests(unittest.TestCase):
    """QUAL-01: detections the user's threshold calls doubtful are not counted."""

    def setUp(self):
        self._prev = get_min_confidence()
        self.addCleanup(set_min_confidence, self._prev)

    def _count(self, whole_photo=(), in_tiles=(), second_look=0.0):
        """Faces counted when the detector reports these (x, y, w, h, score) boxes.

        1600x1200 is the working size, so boxes are in the photo's own pixels.
        """
        def fake_region(_detector, _rgb, x, y, size):
            if size == 1600:
                return [(*b, ()) for b in whole_photo]
            return [(*b, ()) for b in in_tiles if x <= b[0] < x + size and y <= b[1] < y + size]

        rgb = np.zeros((1200, 1600, 3), dtype=np.uint8)
        with patch.object(faces, "_get_detector", return_value=None), \
             patch.object(faces, "_detect_region", side_effect=fake_region), \
             patch.object(faces, "_second_look", return_value=second_look):
            return len(faces.find_faces(rgb))

    def test_doubtful_tile_hits_are_dropped(self):
        set_min_confidence(0.5)
        self.assertEqual(1, self._count(in_tiles=[
            (100, 100, 60, 60, 0.85), (400, 400, 60, 60, 0.75), (900, 600, 60, 60, 0.55)]))

    def test_raising_and_lowering_the_setting_changes_what_counts(self):
        boxes = [(100, 100, 60, 60, 0.95), (400, 400, 60, 60, 0.85), (900, 600, 60, 60, 0.70)]
        for setting, expected in ((0.8, 1), (0.5, 2), (0.1, 3)):
            set_min_confidence(setting)
            self.assertEqual(expected, self._count(in_tiles=boxes), f"setting {setting}")

    def test_doubtful_hit_counts_only_if_the_second_look_agrees(self):
        # An arm or a dress scored 0.5-0.7 by the whole-photo pass used to count,
        # and being large it turned the real faces into bystanders.
        set_min_confidence(0.5)
        for where in ("whole_photo", "in_tiles"):
            hit = {where: [(500, 300, 300, 300, 0.65)]}
            self.assertEqual(0, self._count(**hit, second_look=0.6), where)
            self.assertEqual(1, self._count(**hit, second_look=0.75), where)

    def test_hopeless_tile_hit_gets_no_second_look(self):
        set_min_confidence(0.5)
        self.assertEqual(0, self._count(in_tiles=[(400, 400, 60, 60, 0.55)], second_look=0.99))

    def test_strictness_setting_applies_to_the_second_look(self):
        set_min_confidence(0.8)
        self.assertEqual(0, self._count(in_tiles=[(400, 400, 60, 60, 0.80)], second_look=0.75))

    def test_same_face_in_many_tiles_counts_once(self):
        set_min_confidence(0.5)
        self.assertEqual(1, self._count(
            whole_photo=[(498, 302, 204, 204, 0.55)],
            in_tiles=[(500, 300, 200, 200, 0.95), (510, 305, 195, 190, 0.9),
                      (500, 300, 200, 110, 0.82)]))     # the last is half the face

    def test_set_clamps_and_coerces(self):
        set_min_confidence(1.5)
        self.assertEqual(1.0, get_min_confidence())
        set_min_confidence(-0.2)
        self.assertEqual(0.0, get_min_confidence())
        set_min_confidence("bad")
        self.assertEqual(DEFAULT_FACE_MIN_CONFIDENCE, get_min_confidence())


class ScannerThreadingTests(unittest.TestCase):
    """QUAL-01: the scan sets the threshold before the worker pool runs."""

    def setUp(self):
        self._prev = get_min_confidence()
        self.addCleanup(set_min_confidence, self._prev)

    def test_detect_and_analyze_sets_confidence(self):
        from app.core.scanner import detect_and_analyze_faces, compute_hashes

        def _fake(_fp):
            return {"face_count": 0, "face_area_ratio": 0.0,
                    "face_distance": "none", "subject_isolation": 0.0,
                    "eyes_open": 0.0, "smile": 0.0,
                    "expression_naturalness": 0.0, "head_pose_frontal": 0.0}

        with tempfile.TemporaryDirectory() as folder:
            from PIL import Image
            p = os.path.join(folder, "a.jpg")
            Image.new("RGB", (16, 16)).save(p)
            photos = compute_hashes([p])
            with patch("app.core.scanner.analyze_photo", side_effect=_fake):
                detect_and_analyze_faces(photos, min_confidence=0.8, workers=1)
        self.assertAlmostEqual(0.8, get_min_confidence())


if __name__ == "__main__":
    unittest.main()
