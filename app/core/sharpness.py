"""How sharp a picture, or a face in it, is.

Both measures are the contrast-normalized Laplacian variance of a copy resized to
a fixed size and lightly smoothed. The fixed size makes copies of one photo
comparable at any resolution; the smoothing keeps sensor grain from reading as
detail.

Measured on 56 photos: blurring by 0.1% of the photo's width cuts the typical
score from 188 to 19, while heavy grain leaves it unchanged (200).
"""
import cv2
import numpy as np

# Gray-level standard deviation below which a picture is effectively flat (blank
# wall, corrupt gray frame) and focus cannot be judged at all.
_MIN_CONTRAST_STD = 1.0

# Laplacian variance scales with contrast squared, so without normalizing to one
# contrast level a darker exposure of the SAME frame would read as blurrier.
_REF_CONTRAST_STD = 64.0

_FRAME_SIZE = 1600      # long side the whole photo is judged at ...
_MAX_ENLARGE = 2.0      # ... unless that means blowing a tiny picture up into mush
_GRID = 8               # it is judged in _GRID x _GRID areas ...
_SHARPEST_PERCENTILE = 95   # ... by its sharpest few, i.e. where the camera focused
_FACE_SIZE = 160        # width every face is judged at
_GRAIN_SIGMA = 0.8


def _detail(gray, size: tuple[int, int]) -> np.ndarray:
    shrinking = size[0] < gray.shape[1]
    resized = cv2.resize(
        gray, size, interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_LINEAR)
    return cv2.Laplacian(cv2.GaussianBlur(resized, (0, 0), _GRAIN_SIGMA), cv2.CV_32F)


def _spread(gray) -> float:
    """Standard deviation of the gray levels; 20x faster here than numpy's on big photos."""
    return float(cv2.meanStdDev(gray)[1][0, 0])


def frame_sharpness(gray) -> float:
    """Sharpness of a photo's sharpest areas, so a soft background costs nothing."""
    std = _spread(gray)
    if std < _MIN_CONTRAST_STD:
        return 0.0
    h, w = gray.shape[:2]
    scale = min(_FRAME_SIZE / max(h, w), _MAX_ENLARGE)
    detail = _detail(gray, (max(_GRID, round(w * scale)), max(_GRID, round(h * scale))))
    h, w = detail.shape
    areas = [
        detail[r * h // _GRID:(r + 1) * h // _GRID, c * w // _GRID:(c + 1) * w // _GRID].var()
        for r in range(_GRID) for c in range(_GRID)
    ]
    return float(np.percentile(areas, _SHARPEST_PERCENTILE)) * (_REF_CONTRAST_STD / std) ** 2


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
    height = max(1, round(_FACE_SIZE * face.shape[0] / face.shape[1]))
    return float(_detail(face, (_FACE_SIZE, height)).var()) * (_REF_CONTRAST_STD / std) ** 2


def average_face_sharpness(boxes, values) -> float:
    """The faces' sharpness together, larger ones counting for more. Faces that
    could not be judged (0.0) are left out."""
    judged = [(box.width * box.height, value) for box, value in zip(boxes, values) if value > 0.0]
    weights = sum(area for area, _ in judged)
    return sum(area * value for area, value in judged) / weights if weights else 0.0


def face_sharpness(gray, boxes) -> float:
    """Sharpness of the given faces together. 0.0 if none can be judged."""
    return average_face_sharpness(boxes, [one_face_sharpness(gray, box) for box in boxes])
