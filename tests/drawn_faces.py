"""Faces drawn with code, good enough for the real detector to find.

The repo is public, so tests must not carry photos of real people. This draws a
shaded front-on face that the bundled models recognise, which lets the tests run
the actual detector instead of a stand-in.
"""
import cv2
import numpy as np

_BASE = 400     # drawn once at this size, then scaled, so every copy is identical


def _portrait(eyes_shut: bool) -> np.ndarray:
    """RGB head and shoulders, _BASE pixels square. The face is ~45% of its width."""
    img = np.full((_BASE, _BASE, 3), (150, 165, 175), np.uint8)
    skin, shade, lip = (222, 178, 150), (190, 142, 116), (176, 84, 84)
    hair, white, iris = (52, 36, 28), (245, 242, 238), (60, 40, 30)

    cv2.ellipse(img, (200, 420), (150, 90), 0, 180, 360, (60, 80, 130), -1)     # shoulders
    cv2.rectangle(img, (165, 280), (235, 350), shade, -1)                       # neck
    cv2.ellipse(img, (200, 175), (108, 130), 0, 0, 360, hair, -1)               # hair
    cv2.ellipse(img, (200, 200), (88, 115), 0, 0, 360, skin, -1)                # face
    cv2.ellipse(img, (200, 108), (80, 34), 0, 180, 360, hair, -1)               # fringe
    for side in (-1, 1):
        x = 200 + side * 36
        cv2.ellipse(img, (x, 184), (24, 15), 0, 0, 360, shade, -1)              # eye socket
        if eyes_shut:
            cv2.ellipse(img, (x, 184), (22, 13), 0, 0, 360, skin, -1)
            cv2.ellipse(img, (x, 188), (17, 5), 0, 0, 180, iris, 3)
        else:
            cv2.ellipse(img, (x, 186), (17, 9), 0, 0, 360, white, -1)
            cv2.circle(img, (x, 186), 8, iris, -1)
            cv2.circle(img, (x - 2, 183), 2, white, -1)
        cv2.ellipse(img, (x, 163), (22, 6), 0, 180, 360, hair, 5)               # brow
        cv2.ellipse(img, (200 + side * 52, 232), (18, 14), 0, 0, 360, (226, 160, 140), -1)
        cv2.circle(img, (200 + side * 8, 231), 4, (130, 84, 70), -1)            # nostril
    cv2.line(img, (194, 190), (190, 224), shade, 4)                             # nose
    cv2.ellipse(img, (200, 228), (15, 8), 0, 0, 180, shade, 3)
    cv2.ellipse(img, (200, 262), (32, 11), 0, 0, 360, lip, -1)                  # mouth
    cv2.line(img, (170, 261), (230, 261), (110, 45, 48), 2)
    return cv2.GaussianBlur(img, (0, 0), 2.2)


def draw_people(width: int, height: int, people) -> np.ndarray:
    """An RGB picture of `people`: (centre_x, centre_y, head_px, eyes_shut) each."""
    img = np.full((height, width, 3), (150, 165, 175), np.uint8)
    for cx, cy, head, eyes_shut in people:
        x, y = cx - head // 2, cy - head // 2
        img[y:y + head, x:x + head] = cv2.resize(
            _portrait(eyes_shut), (head, head), interpolation=cv2.INTER_AREA)
    return img
