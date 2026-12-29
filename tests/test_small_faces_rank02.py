"""RANK-02: faces are found and read however small they are in the frame.

These run the real bundled models on drawn faces (tests/drawn_faces.py).
"""
import unittest

import cv2
import numpy as np

from app.core import faces
from drawn_faces import draw_people

OPEN, SHUT = False, True


def _group(head: int, shut: int = 0) -> np.ndarray:
    """A 24-megapixel group photo: two rows of three, the last `shut` people blinking."""
    centres = [(x, y) for y in (1200, 2600) for x in (1000, 3000, 5000)]
    return draw_people(6000, 4000, [
        (x, y, head, SHUT if i >= len(centres) - shut else OPEN)
        for i, (x, y) in enumerate(centres)])


class SmallFaceTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        faces.cleanup()

    def setUp(self):
        previous = faces.get_min_confidence()
        self.addCleanup(faces.set_min_confidence, previous)
        faces.set_min_confidence(faces.DEFAULT_FACE_MIN_CONFIDENCE)

    def test_group_of_six_small_faces_is_fully_found(self):
        # A drawn face is ~45% of its head width: ~1.7% to ~8% of this photo.
        for head in (230, 340, 600, 1000):
            count, _area, distance, _isolation = faces.detect_faces("", rgb=_group(head))
            self.assertEqual((6, "far"), (count, distance), f"head {head}px")

    def test_boxes_sit_on_the_faces_in_full_size_pixels(self):
        boxes = faces.find_faces(draw_people(6000, 4000, [(4800, 900, 600, OPEN)]))
        self.assertEqual(1, len(boxes))
        box = boxes[0]
        self.assertAlmostEqual(4800, box.x + box.width / 2, delta=60)
        self.assertAlmostEqual(900, box.y + box.height / 2, delta=90)

    def test_close_up_is_still_one_close_face(self):
        for head in (590, 420, 360):
            count, _area, distance, isolation = faces.detect_faces(
                "", rgb=draw_people(800, 600, [(400, 300, head, OPEN)]))
            self.assertEqual((1, "close", 1.0), (count, distance, isolation), f"head {head}px")

    def test_second_look_tells_a_face_from_a_wheel(self):
        rgb = draw_people(2000, 1500, [(600, 700, 400, OPEN)])
        cv2.circle(rgb, (1500, 700), 90, (40, 40, 40), -1)
        for angle in range(0, 360, 72):
            tip = (1500 + int(80 * np.cos(np.radians(angle))), 700 + int(80 * np.sin(np.radians(angle))))
            cv2.line(rgb, (1500, 700), tip, (170, 170, 170), 14)
        detector = faces._get_detector()
        face = faces.FaceBox(510, 610, 180, 180, 0.7, False)
        wheel = faces.FaceBox(1410, 610, 180, 180, 0.7, False)
        self.assertGreater(faces._second_look(detector, rgb, face), 0.8)
        self.assertLess(faces._second_look(detector, rgb, wheel), 0.7)

    def test_photo_without_people_has_no_faces(self):
        noise = np.random.default_rng(1).integers(0, 255, (1200, 1600, 3), dtype=np.uint8)
        for rgb in (np.full((1200, 1600, 3), 128, np.uint8), noise):
            self.assertEqual((0, 0.0, "none", 0.0), faces.detect_faces("", rgb=rgb))

    def test_tiny_picture_is_handled(self):
        self.assertEqual(0, faces.detect_faces("", rgb=np.zeros((20, 30, 3), np.uint8))[0])


class GroupExpressionTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        faces.cleanup()

    def test_one_blink_among_six_small_faces_is_noticed(self):
        # Before RANK-02 at most five faces were read, and none of them this small.
        everyone_open = faces.analyze_expressions("", rgb=_group(600))[0]
        one_shut = faces.analyze_expressions("", rgb=_group(600, shut=1))[0]
        self.assertGreater(everyone_open, 0.9)
        self.assertLess(one_shut, everyone_open - 0.2)

    def test_a_blinking_bystander_does_not_count(self):
        subject = (2200, 2000, 1600, OPEN)
        alone = faces.analyze_expressions("", rgb=draw_people(6000, 4000, [subject]))[0]
        rgb = draw_people(6000, 4000, [subject, (5000, 1500, 500, SHUT)])
        self.assertEqual(2, faces.detect_faces("", rgb=rgb)[0])
        self.assertAlmostEqual(alone, faces.analyze_expressions("", rgb=rgb)[0], places=3)


if __name__ == "__main__":
    unittest.main()
