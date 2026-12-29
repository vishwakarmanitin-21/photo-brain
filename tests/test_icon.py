"""The app's icon holds every size, each drawn for that size (a 16 px-only icon once made shortcuts blurry)."""
import os
import unittest

from PIL import Image

from scripts.generate_icon import ASSETS, ICO_SIZES


class TestIcon(unittest.TestCase):
    def test_every_size_is_in_the_file(self):
        with Image.open(os.path.join(ASSETS, "photobrain.ico")) as icon:
            self.assertEqual({(size, size) for size in ICO_SIZES}, set(icon.info["sizes"]))

    def test_small_sizes_are_not_the_large_one_shrunk(self):
        path = os.path.join(ASSETS, "photobrain.ico")
        with Image.open(path) as icon:
            icon.size = (16, 16)
            small = icon.convert("RGBA")
        with Image.open(path) as icon:
            shrunk = icon.convert("RGBA").resize((16, 16), Image.LANCZOS)
        # The large one leaves a margin around the tile; the small one fills its space.
        self.assertEqual(255, small.getpixel((8, 0))[3])
        self.assertLess(shrunk.getpixel((8, 0))[3], 255)


if __name__ == "__main__":
    unittest.main()
