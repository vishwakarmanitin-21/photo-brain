"""Tells screenshots, documents and forwarded graphics from photos (FEAT-11).

No reading of text and no model file: such pictures have even areas, few colours and
strokes on an even ground. A weighted sum of these signs, fitted to 288 pictures sorted
by hand and 501 camera photos. Of 210 forwarded pictures it had never seen, all 66 it
named were clutter and it missed 17: colourful greeting cards and crumpled paper.
"""
import os
import re

import cv2
import numpy as np

SCREENSHOT = "Screenshot"
DOCUMENT = "Document or graphic"

_SIDE = 512         # the signs are measured at this size
_LIMIT = 1.0
# A camera's own file is a photo unless it plainly shows a page or a screen. Of 497
# camera photos the most suspicious scored 1.9 (a sparkler in the dark), pages 3 and more.
_CAMERA_LIMIT = 2.5
# People against the night: mostly black and even like a dark screen, but without writing.
_NIGHT = 1.5
_BLACK, _NO_WRITING = 0.3, 0.07

# "Screenshot_2024…", "Screen Shot 2024…", "Screen Capture…"
_SCREENSHOT_NAME = re.compile(r"screen[ _-]?(shot|capture|grab)", re.IGNORECASE)

# Mean, spread and weight of each sign, in the order of _signs().
_MODEL = np.array([
    (0.447, 0.198, 0.478),
    (-2.153, 0.864, 0.875),
    (-1.261, 0.584, 0.688),
    (0.399, 0.131, 0.957),
    (0.306, 0.077, 0.716),
    (0.284, 0.090, 0.448),
    (0.678, 0.135, 1.214),
    (0.491, 0.147, 0.644),
    (0.374, 0.260, 0.415),
])
_CONSTANT = -1.689
_WRITING = 4        # its place in _signs()


def clutter_certainty(filepath: str, picture: np.ndarray, from_camera: bool) -> float:
    """How surely this is no photo; 0 = a photo. `picture`: RGB, any size."""
    certainty = 0.0
    if min(picture.shape[:2]) >= 32:
        picture = _shrink(picture)
        signs = _signs(picture)
        certainty = _score(signs) - (_CAMERA_LIMIT if from_camera else _LIMIT)
        if (picture.max(axis=2) < 24).mean() > _BLACK and signs[_WRITING] ** 2 < _NO_WRITING:
            certainty -= _NIGHT
    if is_screenshot(filepath):
        certainty = max(certainty, 0.01)
    return max(0.0, float(certainty))


def is_screenshot(filepath: str) -> bool:
    return bool(_SCREENSHOT_NAME.search(os.path.basename(filepath)))


def name_clutter(filepath: str) -> str:
    """What to call it, in the user's words."""
    return SCREENSHOT if is_screenshot(filepath) else DOCUMENT


def _shrink(picture: np.ndarray) -> np.ndarray:
    scale = _SIDE / max(picture.shape[:2])
    return cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else picture


def _score(signs: np.ndarray) -> float:
    mean, spread, weight = _MODEL.T
    return float(((signs - mean) / spread) @ weight + _CONSTANT)


def _signs(picture: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(picture, cv2.COLOR_RGB2GRAY)
    near = np.ones((3, 3), np.uint8)
    even = _contrast(gray, near) <= 2

    shades = (picture >> 4).astype(np.int32)
    counts = np.bincount((shades[..., 0] << 8 | shades[..., 1] << 4 | shades[..., 2]).ravel(), minlength=4096)
    counts = np.sort(counts)[::-1] / gray.size

    stroke_width = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    dark = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, stroke_width) > 40
    light = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, stroke_width) > 40
    paper = _contrast(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, stroke_width), near)     # without its writing

    across, down = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0)), np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1))
    size = np.hypot(across, down)
    edges = size > 80
    straight = (np.minimum(across, down) < 0.12 * size)[edges].mean() if edges.sum() > 50 else 0.0

    colour = cv2.cvtColor(picture, cv2.COLOR_RGB2HSV)[..., 1]
    return np.array([
        np.sqrt(even.mean()),
        np.log(counts[0] + 0.01),               # the most common colour ...
        np.log(counts[:5].sum() + 0.01),        # ... and the five most common
        np.sqrt((dark | light).mean()),
        np.sqrt(_writing(dark, light, paper)),
        straight,
        (paper <= 6).mean(),
        np.sqrt(colour.mean() / 255),
        (colour < 30).mean(),
    ])


def _contrast(gray: np.ndarray, area: np.ndarray) -> np.ndarray:
    return cv2.dilate(gray, area) - cv2.erode(gray, area)


def _writing(dark: np.ndarray, light: np.ndarray, paper: np.ndarray) -> float:
    """Share of 16x16 places with strokes, all darker or all lighter than an even ground."""
    h, w = (side // 16 for side in dark.shape)

    def share(mask: np.ndarray) -> np.ndarray:
        return mask[:h * 16, :w * 16].reshape(h, 16, w, 16).mean((1, 3))

    strokes = share(dark | light)
    one_sided = np.maximum(share(dark), share(light)) > 0.7 * strokes
    return float(((strokes > 0.08) & (strokes < 0.6) & (share(paper <= 12) > 0.55) & one_sided).mean())
