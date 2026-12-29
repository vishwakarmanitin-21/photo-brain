"""PERF-01: grouping is fast and groups exactly as before. RANK-07: rotated copies match."""
import os
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta

import numpy as np
from PIL import Image

from app.core.clustering import _within_time_gap, build_clusters
from app.core.hashing import compute_phash, hamming_distance, phash_and_gray
from app.core.models import Photo


def _photos(count, seed=1, scenes=None):
    """Made-up shots: scenes of a few near-identical frames, some without hash or time."""
    rng = random.Random(seed)
    photos, scene = [], 0
    for i in range(count):
        if i % 4 == 0:
            scene = rng.getrandbits(64) if scenes is None else rng.choice(scenes)
        flips = sum(1 << b for b in rng.sample(range(64), rng.choice((0, 2, 5, 8, 12))))
        when = datetime(2026, 1, 1) + timedelta(seconds=rng.choice((20, 4000)) * i)
        photos.append(Photo(
            id=f"p{i}", filepath=f"C:/x/{i:06}.jpg", filename=f"{i}.jpg", file_size=1, sha256=f"s{i}",
            phash=None if i % 97 == 0 else f"{scene ^ flips:016x}", quality_score=rng.random(),
            exif_datetime=None if i % 31 == 0 else when.isoformat()))
    return photos


def _one_by_one(photos, threshold, gap):
    """The plain definition: join the first anchor that is alike and close in time."""
    anchors, groups = [], {}
    for rep in sorted(photos, key=lambda p: (-p.quality_score, p.filepath)):
        chosen = next((a for a in anchors if rep.phash and a.phash
                       and hamming_distance(rep.phash, a.phash) <= threshold and _within_time_gap(rep, a, gap)), None)
        if chosen is None:
            anchors.append(rep)
        groups.setdefault((chosen or rep).id, set()).add(rep.id)
    return {frozenset(g) for g in groups.values()}


class GroupingTests(unittest.TestCase):
    def test_same_groups_as_comparing_one_by_one(self):
        rng = random.Random(5)
        crowded = [rng.getrandbits(64) for _ in range(6)]       # many shots alike, so order matters
        for photos in (_photos(400), _photos(400, 2, crowded)):
            for gap in (1800.0, None):
                _, found = build_clusters(photos, 11, gap)
                self.assertEqual(_one_by_one(photos, 11, gap), {frozenset(p.id for p in g) for g in found.values()})

    def test_a_huge_folder_takes_seconds(self):
        photos = _photos(20000)
        start = time.perf_counter()
        build_clusters(photos)
        self.assertLess(time.perf_counter() - start, 10)        # 0.6 s on a fast PC; minutes before


class RotatedCopyTests(unittest.TestCase):
    def test_a_sideways_original_matches_its_upright_copy(self):
        rng = np.random.default_rng(4)
        blocks = rng.integers(0, 255, (6, 9), dtype=np.uint8)
        scene = Image.fromarray(np.kron(blocks, np.ones((60, 60), np.uint8))).convert("RGB")
        stored_for = {1: None, 2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
                      4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_90,
                      7: Image.Transpose.TRANSVERSE, 8: Image.Transpose.ROTATE_270}
        with tempfile.TemporaryDirectory() as folder:
            upright = os.path.join(folder, "copy.jpg")
            scene.save(upright, quality=90)
            expected = compute_phash(upright)
            for tag, turn in stored_for.items():
                exif = Image.Exif()
                exif[0x0112] = tag
                path = os.path.join(folder, f"original{tag}.jpg")
                (scene if turn is None else scene.transpose(turn)).save(path, quality=90, exif=exif)
                self.assertLessEqual(hamming_distance(expected, compute_phash(path)), 4, tag)
                self.assertEqual(compute_phash(path), phash_and_gray(path)[0])


if __name__ == "__main__":
    unittest.main()
