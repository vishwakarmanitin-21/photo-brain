"""RANK-03/04/05/06: focus is judged where it matters, and a photo without people
is judged on what applies to it."""
import os
import sqlite3
import tempfile
import unittest

import cv2
import numpy as np

from app.core.faces import FaceBox
from app.core.models import Cluster, Photo, Verdict
from app.core.scanner import assign_verdicts
from app.core.scoring import (
    KEEP_GAP, compute_quality_score, is_low_quality, rescore_with_faces, score_lost_faces,
)
from app.core.session_store import SessionStore
from app.core.sharpness import face_sharpness, frame_sharpness


def _texture(width=1600, height=1200, seed=1) -> np.ndarray:
    """Gray picture with detail at every scale, like foliage or a crowd."""
    rng = np.random.default_rng(seed)
    img = np.zeros((height, width), np.float32)
    for cell in (2, 5, 12, 40, 160):
        noise = rng.normal(0, 1, (height // cell + 1, width // cell + 1)).astype(np.float32)
        img += cv2.resize(noise, (width, height), interpolation=cv2.INTER_CUBIC)
    return np.clip(128 + 28 * img, 0, 255).astype(np.uint8)


def _blur(img, sigma):
    return cv2.GaussianBlur(img, (0, 0), sigma)


class FrameSharpnessTests(unittest.TestCase):
    def test_soft_background_costs_nothing(self):
        sharp = _texture()
        portrait = _blur(sharp, 8)
        portrait[300:900, 500:1100] = sharp[300:900, 500:1100]
        self.assertGreater(frame_sharpness(portrait), 0.7 * frame_sharpness(sharp))
        self.assertGreater(frame_sharpness(portrait), 10 * frame_sharpness(_blur(sharp, 8)))

    def test_grain_is_not_sharpness(self):
        # RANK-06: a blurred, grainy frame used to outscore the crisp original.
        sharp = _texture(4000, 3000)
        grain = np.random.default_rng(2).normal(0, 12, sharp.shape)
        grainy_blur = np.clip(_blur(sharp, 12) + grain, 0, 255).astype(np.uint8)
        self.assertGreater(frame_sharpness(sharp), 3 * frame_sharpness(grainy_blur))

    def test_small_copy_never_beats_the_original(self):
        # RANK-05: shrinking packs edges closer together, which used to read as sharper.
        original = _texture(4000, 3000)
        for width in (1000, 640):
            copy = cv2.resize(original, (width, width * 3 // 4), interpolation=cv2.INTER_AREA)
            self.assertLess(frame_sharpness(copy), frame_sharpness(original), width)


class FaceSharpnessTests(unittest.TestCase):
    def test_reads_the_face_and_not_the_background(self):
        sharp = _texture()
        face = FaceBox(600, 400, 300, 300, 0.9, True)
        on_face, on_background = _blur(sharp, 5), sharp.copy()
        on_face[400:700, 600:900] = sharp[400:700, 600:900]
        on_background[400:700, 600:900] = _blur(sharp, 5)[400:700, 600:900]
        self.assertGreater(face_sharpness(on_face, [face]), 5 * face_sharpness(on_background, [face]))

    def test_grain_is_not_focus(self):
        # RANK-06: in dim light a blurred, grainy face used to beat the crisp one.
        rng = np.random.default_rng(3)
        crisp = np.full((400, 400), 150, np.uint8)      # smooth skin with a few hard features
        for x, y, w, h in ((90, 130, 70, 22), (240, 130, 70, 22), (185, 170, 28, 80), (130, 290, 140, 24)):
            crisp[y:y + h, x:x + w] = 60
        face = FaceBox(0, 0, 400, 400, 0.9, True)

        def grainy(img):
            return np.clip(img + rng.normal(0, 14, img.shape), 0, 255).astype(np.uint8)

        clean = face_sharpness(crisp, [face])
        self.assertLess(face_sharpness(grainy(crisp), [face]), 1.05 * clean)
        self.assertGreater(face_sharpness(grainy(crisp), [face]), 0.5 * clean)
        self.assertGreater(clean, 5 * face_sharpness(grainy(_blur(crisp, 9)), [face]))
        self.assertGreater(face_sharpness(_blur(crisp, 60), [face]), 0.0)   # judged, and very soft

    def test_nothing_to_judge(self):
        self.assertEqual(0.0, face_sharpness(_texture(), []))
        self.assertEqual(0.0, face_sharpness(_texture(), [FaceBox(10, 10, 4, 4, 0.9, False)]))
        self.assertEqual(0.0, face_sharpness(np.full((500, 500), 90, np.uint8),
                                             [FaceBox(100, 100, 200, 200, 0.9, True)]))

    def test_frame_focused_on_the_person_wins(self):
        # RANK-04 (E4): the frame that hit the background used to win 0.79 to 0.69.
        people = dict(brightness=128.0, face_count=1, eyes_open_score=0.9, smile_score=0.5,
                      subject_isolation=1.0, expression_naturalness=0.9, head_pose_frontal=0.8)
        hit = compute_quality_score(sharpness=90.0, face_sharpness=90.0, **people)
        missed = compute_quality_score(sharpness=400.0, face_sharpness=12.0, **people)
        self.assertGreater(hit, missed + KEEP_GAP)


def _photo(pid, sharp=150.0, bright=128.0, faces=0, **signals) -> Photo:
    p = Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=10,
              sharpness=sharp, brightness=bright, face_count=faces, **signals)
    p.quality_score = rescore_with_faces(p)
    return p


GOOD_FACE = dict(eyes_open_score=0.8, smile_score=0.4, subject_isolation=1.0,
                 expression_naturalness=0.95, head_pose_frontal=0.7, face_sharpness=150.0)


class NoFaceTests(unittest.TestCase):
    def test_scenery_ranks_beside_people_photos(self):
        # RANK-03: a perfect landscape used to stop at 0.58, below a mediocre portrait.
        scenery, portrait = _photo("lake"), _photo("mum", faces=1, **GOOD_FACE)
        self.assertAlmostEqual(portrait.quality_score, scenery.quality_score, delta=0.05)
        self.assertGreater(_photo("sharp_lake", 900.0).quality_score, portrait.quality_score)

    def test_junk_without_faces_is_still_junk(self):
        self.assertTrue(is_low_quality(_photo("blur", 2.3)))
        self.assertTrue(is_low_quality(_photo("black", 150.0, 22.0)))
        self.assertFalse(is_low_quality(_photo("lake", 60.0)))

    def test_lost_face_is_compared_as_a_people_photo(self):
        group = [_photo("a", faces=1, **GOOD_FACE), _photo("b", faces=1, **GOOD_FACE), _photo("turned", 400.0)]
        clusters = [Cluster(id="c", label="Cluster 1", member_count=3)]
        self.assertGreater(group[2].quality_score, group[0].quality_score)   # as a "landscape"
        assign_verdicts(clusters, {"c": group}, keep_per_cluster=3)
        turned = next(p for p in group if p.id == "turned")
        self.assertEqual(Verdict.ARCHIVE, turned.verdict)
        self.assertNotEqual("turned", clusters[0].representative_photo_id)

    def test_mostly_faceless_group_is_left_alone(self):
        group = [_photo("a", faces=1, **GOOD_FACE), _photo("b"), _photo("c")]
        before = [p.quality_score for p in group]
        score_lost_faces(group)
        self.assertEqual(before, [p.quality_score for p in group])


class OlderSessionTests(unittest.TestCase):
    def test_v8_scores_without_faces_are_stretched_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.db")
            store = SessionStore(path)
            store.create_session("s", folder)
            store.insert_photos_batch("s", [_photo("lake"), _photo("mum", faces=1, **GOOD_FACE)])
            store.close()
            conn = sqlite3.connect(path)
            conn.execute("UPDATE photos SET quality_score = 0.4")
            conn.execute("ALTER TABLE photos DROP COLUMN face_sharpness")
            conn.execute("PRAGMA user_version=8")
            conn.commit()
            conn.close()
            for _ in range(2):      # reopening must not stretch again
                store = SessionStore(path)
                got = {p.id: p.quality_score for p in store.get_photos_by_session("s")}
                store.close()
            self.assertAlmostEqual(0.4 * 0.874 / 0.58, got["lake"])
            self.assertAlmostEqual(0.4, got["mum"])


if __name__ == "__main__":
    unittest.main()
