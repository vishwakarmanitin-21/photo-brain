"""RANK-17: a photo that shows nothing is set aside; a plain sky with something in it is not."""
import unittest

import numpy as np

from app.core.auto_shortlist import find_fault, suggest
from app.core.models import Photo, Verdict
from app.core.scoring import compute_quality_score, is_low_quality
from app.core.sharpness import frame_sharpness, shows_nothing

H, W = 1200, 1600
_Y, _X = np.mgrid[0:H, 0:W]


def _grainy(picture) -> np.ndarray:
    grain = np.random.default_rng(7).normal(0, 4, (H, W))
    return np.clip(picture + grain, 0, 255).astype(np.uint8)


def _finger() -> np.ndarray:
    """Skin over the lens: a slow change of light and grain."""
    return 110 + 40 * _Y / H + 15 * _X / W


def _photo(gray) -> Photo:
    sharpness, brightness = frame_sharpness(gray), float(gray.mean())
    return Photo(id="a", filepath="C:/x/a.jpg", filename="a.jpg", file_size=1, sharpness=sharpness,
                 brightness=brightness, quality_score=compute_quality_score(sharpness, brightness))


class BlankPhotoTests(unittest.TestCase):
    def test_a_finger_over_the_lens_shows_nothing(self):
        photo = _photo(_grainy(_finger()))
        self.assertEqual(0.0, photo.sharpness)
        self.assertTrue(is_low_quality(photo))
        self.assertEqual("Shows nothing", find_fault(photo))

    def test_nobody_is_asked_about_blank_photos(self):
        for level in (0.1, 1.0):        # black, and in full light
            photo = _photo(_grainy(_finger() * level))
            found = suggest([photo])[photo.id]
            self.assertEqual((Verdict.ARCHIVE, "Shows nothing", False), (found.verdict, found.reason, found.check))

    def test_a_printed_date_does_not_make_it_a_photo(self):
        picture = _finger()
        picture[1130:1160, 1200:1560] = 250
        dated = _grainy(picture)
        for turned in range(4):     # the file may be stored lying on its side
            self.assertTrue(shows_nothing(np.rot90(dated, turned)), turned)

    def test_a_moon_in_an_empty_sky_is_a_photo(self):
        for sky in (12.0, 150.0):
            for y, x in ((400, 700), (150, 1420)):
                picture = np.full((H, W), sky)
                picture[(_Y - y) ** 2 + (_X - x) ** 2 < 12 ** 2] = 250
                self.assertFalse(shows_nothing(_grainy(picture)), (sky, y, x))

    def test_a_soft_picture_is_blurry_not_blank(self):
        picture = 110 + 60 * np.sin(_X / 150) * np.sin(_Y / 150)
        self.assertFalse(shows_nothing(_grainy(picture)))


if __name__ == "__main__":
    unittest.main()
