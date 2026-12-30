"""How sharp a picture, or a face in it, is.

Both measures are the contrast-normalized Laplacian variance of a copy resized to
a fixed size and lightly smoothed. The fixed size makes copies of one photo
comparable at any resolution; the smoothing keeps sensor grain from reading as
detail.

Measured on 56 photos: blurring by 0.1% of the photo's width cuts the typical
score from 188 to 19, while heavy grain leaves it unchanged (200).

A face is small, so smoothing alone can't remove its grain. But grain is everywhere
and features are not: what even a face's smoothest areas show is taken off. On 203
faces made grainy the measure then beat the clean original 3 to 11% of the time
instead of always, and blurred, grainy ones 0 to 4% instead of 51 to 98%.
"""
import cv2
import numpy as np

# Gray-level standard deviation below which a picture is effectively flat (blank
# wall, corrupt gray frame) and focus cannot be judged at all.
_MIN_CONTRAST_STD = 1.0

# Laplacian variance scales with contrast squared, so without normalizing to one
# contrast level a darker exposure of the SAME frame would read as blurrier.
_REF_CONTRAST_STD = 64.0

# A photo that shows nothing (a finger over the lens, a pocket) has only grain and a slow
# change of light, and scaled to one contrast its grain reads as detail. Shrunk to
# _TINY_SIZE the grain is gone, and no area differs from the next by more than this. Of 5,832
# photos this names 62, all of them blank; a small moon in an empty
# sky measures 15 (RANK-17).
_BLANK_STEP = 8.0
_TINY_SIZE = 64
_DATE_STRIP = 0.08      # some cameras print the date along one edge

_FRAME_SIZE = 1600      # long side the whole photo is judged at ...
_MAX_ENLARGE = 2.0      # ... unless that means blowing a tiny picture up into mush
_GRID = 8               # it is judged in _GRID x _GRID areas ...
_SHARPEST_PERCENTILE = 95   # ... by its sharpest few, i.e. where the camera focused
_FACE_SIZE = 160        # width every face is judged at
_LEAST = 0.1
_GRAIN_SIGMA = 0.8
_SMOOTHEST_PERCENTILE = 25  # the areas of a face that show its grain, not its features


def _detail(gray, size: tuple[int, int]) -> np.ndarray:
    shrinking = size[0] < gray.shape[1]
    resized = cv2.resize(
        gray, size, interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_LINEAR)
    return cv2.Laplacian(cv2.GaussianBlur(resized, (0, 0), _GRAIN_SIGMA), cv2.CV_32F)


def _areas(detail) -> list[float]:
    """How much detail each of the _GRID x _GRID areas shows."""
    h, w = detail.shape
    return [
        detail[r * h // _GRID:(r + 1) * h // _GRID, c * w // _GRID:(c + 1) * w // _GRID].var()
        for r in range(_GRID) for c in range(_GRID)
    ]


def _spread(gray) -> float:
    """Standard deviation of the gray levels; 20x faster here than numpy's on big photos."""
    return float(cv2.meanStdDev(gray)[1][0, 0])


def shows_nothing(gray) -> bool:
    """Whether a photo is blank but for grain, a slow change of light and a printed date."""
    h, w = gray.shape[:2]
    scale = _TINY_SIZE / max(h, w)
    if scale >= 1:
        return False        # an icon: too small to tell
    tiny = cv2.resize(gray, (max(_GRID, round(w * scale)), max(_GRID, round(h * scale))),
                      interpolation=cv2.INTER_AREA).astype(np.int16)
    # The date may be along any edge, because the photo may not be upright here.
    y, x = (max(1, round(side * _DATE_STRIP)) for side in tiny.shape)
    return min(_largest_step(part) for part in (tiny[:-y], tiny[y:], tiny[:, :-x], tiny[:, x:])) <= _BLANK_STEP


def _largest_step(tiny: np.ndarray) -> int:
    return max(int(np.abs(np.diff(tiny, axis=axis)).max()) for axis in (0, 1))


def frame_sharpness(gray) -> float:
    """Sharpness of a photo's sharpest areas, so a soft background costs nothing. 0.0 if it
    shows nothing that could be in focus."""
    std = _spread(gray)
    if std < _MIN_CONTRAST_STD or shows_nothing(gray):
        return 0.0
    h, w = gray.shape[:2]
    scale = min(_FRAME_SIZE / max(h, w), _MAX_ENLARGE)
    detail = _detail(gray, (max(_GRID, round(w * scale)), max(_GRID, round(h * scale))))
    return float(np.percentile(_areas(detail), _SHARPEST_PERCENTILE)) * (_REF_CONTRAST_STD / std) ** 2


def one_face_sharpness(gray, box) -> float:
    """Sharpness of one face, 0.0 if it is too small or flat to judge. `box` needs
    x, y, width and height in pixels of `gray`."""
    face = gray[max(0, int(box.y)):int(box.y + box.height),
                max(0, int(box.x)):int(box.x + box.width)]
    if min(face.shape[:2]) < _GRID:
        return 0.0
    std = float(face.std())
    if std < _MIN_CONTRAST_STD:
        return 0.0
    detail = _detail(face, (_FACE_SIZE, max(_GRID, round(_FACE_SIZE * face.shape[0] / face.shape[1]))))
    features = float(detail.var() - np.percentile(_areas(detail), _SMOOTHEST_PERCENTILE))
    # Judged, however blurred: 0.0 would say that it could not be.
    return max(_LEAST, features * (_REF_CONTRAST_STD / std) ** 2)


def average_face_sharpness(boxes, values) -> float:
    """The faces' sharpness together, larger ones counting for more. Faces that
    could not be judged (0.0) are left out."""
    judged = [(box.width * box.height, value) for box, value in zip(boxes, values) if value > 0.0]
    weights = sum(area for area, _ in judged)
    return sum(area * value for area, value in judged) / weights if weights else 0.0


def face_sharpness(gray, boxes) -> float:
    """Sharpness of the given faces together. 0.0 if none can be judged."""
    return average_face_sharpness(boxes, [one_face_sharpness(gray, box) for box in boxes])
