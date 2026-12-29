"""Face detection and expression analysis (mediapipe Tasks API).

The bundled detector (BlazeFace short-range) shrinks whatever it is given to
128x128, so over a whole photo it only sees faces wider than about a fifth of
the frame. Smaller faces are found by running it over overlapping tiles of a
working copy, then looking again, centred, at anything it was unsure of (RANK-02).
"""
import logging
import os
import sys
import tempfile
import threading
import urllib.request
from dataclasses import dataclass, replace
from typing import Iterable

import cv2
import numpy as np
from scipy.spatial.transform import Rotation

from app.core import video
from app.core.image_io import read_image
from app.core.models import Face
from app.core.offline import load_mediapipe
from app.core.scoring import compute_quality_score
from app.core.sharpness import average_face_sharpness, frame_sharpness, one_face_sharpness
from app.util.paths import is_video

log = logging.getLogger("photobrain.faces")

# Detectors are held per-thread: a single mediapipe task is not safe for
# concurrent detect() calls, so the parallel face phase gives each worker
# thread its own instance. All created instances are tracked for cleanup.
_thread_local = threading.local()
_instances: list = []
_instances_lock = threading.Lock()

_MODELS = {
    "detector": {
        "url": (
            "https://storage.googleapis.com/mediapipe-models/"
            "face_detector/blaze_face_short_range/float16/latest/"
            "blaze_face_short_range.tflite"
        ),
        "filename": "blaze_face_short_range.tflite",
    },
    "landmarker": {
        "url": (
            "https://storage.googleapis.com/mediapipe-models/"
            "face_landmarker/face_landmarker/float16/1/"
            "face_landmarker.task"
        ),
        "filename": "face_landmarker.task",
    },
}

# Tiled detection (RANK-02). Tile sizes are fractions of the working copy's long
# side: together they cover faces from close-up down to ~1.5% of the photo's width.
_WORKING_LONG_SIDE = 1600
_TILE_DIVISORS = (2, 4, 6.5, 10)
_TILE_STRIDE = 0.6      # neighbouring tiles overlap by 40%, so no face is only ever cut in half
_MIN_TILE = 96          # below this a tile is mostly upscaling blur
_UNSURE_DIVISOR = 10    # tiles this small misread often enough that every hit is looked at again

# The second look: the face fills 1/2, then 1/3, of a crop scaled to this size.
_SECOND_LOOK_ZOOMS = (2.0, 3.0)
_SECOND_LOOK_SIZE = 256

# QUAL-01: minimum detector confidence a detection must reach to be counted.
# The mediapipe detector runs with a permissive 0.3 floor; this post-filter is
# the user-tunable threshold that keeps low-confidence false faces from
# inflating the quality score. The detector's own score must clear a stricter
# bar derived from it (_required_score). Set once (main thread) before the face
# pool starts, then read by worker threads.
DEFAULT_FACE_MIN_CONFIDENCE = 0.5
_min_confidence = DEFAULT_FACE_MIN_CONFIDENCE


def set_min_confidence(value: float) -> None:
    global _min_confidence
    try:
        _min_confidence = max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        _min_confidence = DEFAULT_FACE_MIN_CONFIDENCE


def get_min_confidence() -> float:
    return _min_confidence


def _required_score() -> float:
    """The detector score that counts as a face outright, given the user's threshold.

    A photo is ~300 tiles, so the detector gets ~300 chances to mistake a hand
    or a patterned fabric for a face. Checked by eye on 141 event photos: at
    0.5-0.6 nearly every hit was false, at 0.7-0.8 about a quarter, at 0.8 and
    above 2 of 341. The default threshold of 0.5 therefore maps to 0.8.
    """
    return 0.6 + 0.4 * _min_confidence


# A hit this far below the required score is worth a second look, and passes it
# at this much below. On the same photos this added 138 faces, many side-on or
# partly covered, of which about 4 were false (car wheels, hands).
_DOUBTFUL_MARGIN = 0.2
_SECOND_LOOK_MARGIN = 0.1


@dataclass(frozen=True)
class FaceBox:
    """One face, in pixels of the full-size photo."""
    x: float
    y: float
    width: float
    height: float
    score: float
    close: bool     # seen in the whole-photo pass, i.e. it fills a big part of the frame
    # Its right eye, left eye, nose tip and mouth (the person's own right and left).
    points: tuple[tuple[float, float], ...] = ()

    @property
    def area(self) -> float:
        return self.width * self.height


def _bundled_model_path(filename: str):
    """Return the model shipped inside the app package, if present."""
    if getattr(sys, "frozen", False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
    path = os.path.join(base, "assets", "models", filename)
    return path if os.path.isfile(path) else None


# The face-matching model is never fetched by the app: the terms of the photos it was
# trained on are not settled for a public release, so it is not in the repo either.
_MATCHER_FILE = "face_recognition_sface_2021dec.onnx"


def _matcher_path():
    path = _bundled_model_path(_MATCHER_FILE)
    if path is None:
        cached = os.path.join(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()),
                              "PhotoBrain", "models", _MATCHER_FILE)
        path = cached if os.path.isfile(cached) else None
    return path


def can_match_faces() -> bool:
    """Whether this PC has the model that tells people apart."""
    return _matcher_path() is not None


def _get_model_path(model_key: str) -> str:
    """Return a local model path: bundled → user cache → atomic download.

    Models ship inside the package so a fresh install works fully offline.
    The download fallback exists for source checkouts that predate the
    bundled files being fetched.
    """
    info = _MODELS[model_key]

    bundled = _bundled_model_path(info["filename"])
    if bundled:
        return bundled

    # %LOCALAPPDATA%, not %TEMP%: Windows Storage Sense routinely clears
    # %TEMP%, which forced silent re-downloads (or silent no-face scans
    # when offline).
    cache_dir = os.path.join(
        os.environ.get("LOCALAPPDATA", tempfile.gettempdir()),
        "PhotoBrain", "models",
    )
    os.makedirs(cache_dir, exist_ok=True)
    model_path = os.path.join(cache_dir, info["filename"])
    if os.path.exists(model_path):
        return model_path

    # Atomic download: a partial file must never occupy the final path —
    # it would poison face detection on every later run.
    log.info("Downloading %s model...", model_key)
    part_path = f"{model_path}.part"
    try:
        urllib.request.urlretrieve(info["url"], part_path)
        if os.path.getsize(part_path) < 10_000:
            raise OSError("model download truncated")
        os.replace(part_path, model_path)
    finally:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
    log.info("Model saved to %s", model_path)
    return model_path


def _get_detector():
    """Get or create this thread's face detector."""
    detector = getattr(_thread_local, "detector", None)
    if detector is None:
        mp = load_mediapipe()
        model_path = _get_model_path("detector")
        opts = mp.tasks.vision.FaceDetectorOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=model_path),
            min_detection_confidence=0.3,
        )
        detector = mp.tasks.vision.FaceDetector.create_from_options(opts)
        _thread_local.detector = detector
        with _instances_lock:
            _instances.append(detector)
    return detector


def _tile_starts(length: int, tile: int) -> list[int]:
    """Evenly spaced tile positions covering `length`, flush with both ends."""
    if tile >= length:
        return [0]
    count = int(np.ceil((length - tile) / (tile * _TILE_STRIDE))) + 1
    return [round(i * (length - tile) / (count - 1)) for i in range(count)]


def _same_face(a: FaceBox, b: FaceBox) -> bool:
    """True if two boxes cover the same face, including a partial view of it."""
    overlap_w = min(a.x + a.width, b.x + b.width) - max(a.x, b.x)
    overlap_h = min(a.y + a.height, b.y + b.height) - max(a.y, b.y)
    if overlap_w <= 0 or overlap_h <= 0:
        return False
    shared = overlap_w * overlap_h
    return (shared / (a.area + b.area - shared) > 0.3
            or shared / min(a.area, b.area) > 0.6)


def _merge_boxes(boxes: list[FaceBox]) -> list[FaceBox]:
    """Collapse repeat sightings of a face into its most confident box."""
    merged: list[FaceBox] = []
    for box in sorted(boxes, key=lambda b: (-b.score, b.y, b.x, b.width, b.height)):
        if not any(_same_face(box, kept) for kept in merged):
            merged.append(box)
    return merged


def _detect_region(detector, rgb, x: int, y: int, size: int) -> list[tuple]:
    """Raw detections in one square of `rgb`, as (x, y, w, h, score, points) in its pixels."""
    mp = load_mediapipe()

    part = np.ascontiguousarray(rgb[y:y + size, x:x + size])
    part_h, part_w = part.shape[:2]
    result = detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=part))
    found = []
    for det in result.detections or []:
        bb = det.bounding_box
        points = tuple((p.x * part_w + x, p.y * part_h + y) for p in (det.keypoints or [])[:4])
        found.append((bb.origin_x + x, bb.origin_y + y, bb.width, bb.height,
                      float(det.categories[0].score), points))
    return found


def _square_around(rgb, box: FaceBox, zoom: float, border: int):
    """A square crop centred on a face and `zoom` times its size, or None.

    Where the photo ends the crop is filled in, so the face stays central.
    """
    h, w = rgb.shape[:2]
    side = max(box.width, box.height) * zoom
    left, top = int(box.x + box.width / 2 - side / 2), int(box.y + box.height / 2 - side / 2)
    right, bottom = int(left + side), int(top + side)
    crop = rgb[max(0, top):min(h, bottom), max(0, left):min(w, right)]
    if crop.size == 0:
        return None
    return cv2.copyMakeBorder(
        crop, max(0, -top), max(0, bottom - h), max(0, -left), max(0, right - w), border)


def _second_look(detector, rgb, box: FaceBox) -> float:
    """The lower of two centred scores for a doubtful hit; 0.0 if it isn't seen again.

    A tile cuts the photo at an arbitrary place, which costs real faces part of
    their score. Centred, they recover it, while hands and wheels mostly don't.
    """
    size = _SECOND_LOOK_SIZE
    lowest = 1.0
    for zoom in _SECOND_LOOK_ZOOMS:
        crop = _square_around(rgb, box, zoom, cv2.BORDER_CONSTANT)
        if crop is None:
            return 0.0
        crop = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA)
        score = 0.0
        for x, y, w, h, found, _ in _detect_region(detector, crop, 0, 0, size):
            off_centre = max(abs(x + w / 2 - size / 2), abs(y + h / 2 - size / 2)) / size
            if off_centre < 0.12 and 0.6 < w * zoom / size < 1.6:
                score = max(score, found)
        lowest = min(lowest, score)
    return lowest


def find_faces(rgb) -> list[FaceBox]:
    """Every face in a decoded photo, most confident first.

    One pass over the whole photo catches close-ups; overlapping tiles of four
    sizes catch everyone else. Clear hits count, doubtful ones get a second look.
    """
    h, w = rgb.shape[:2]
    if h == 0 or w == 0:
        return []
    detector = _get_detector()

    scale = min(1.0, _WORKING_LONG_SIDE / max(h, w))
    work = rgb
    if scale < 1.0:
        work = cv2.resize(rgb, (max(round(w * scale), 1), max(round(h * scale), 1)),
                          interpolation=cv2.INTER_AREA)
    work_h, work_w = work.shape[:2]
    long_side = max(work_h, work_w)

    def hits(x: int, y: int, size: int, bar: float) -> list[FaceBox]:
        return [FaceBox(bx / scale, by / scale, bw / scale, bh / scale, score, False,
                        tuple((px / scale, py / scale) for px, py in points))
                for bx, by, bw, bh, score, points in _detect_region(detector, work, x, y, size)
                if score >= bar and bw > 0 and bh > 0]

    required = _required_score()
    whole = hits(0, 0, long_side, _min_confidence)
    sure = [b for b in whole if b.score >= required]
    doubtful = [b for b in whole if b.score < required]
    for divisor in _TILE_DIVISORS:
        tile = round(long_side / divisor)
        if tile < _MIN_TILE:
            break
        for y in _tile_starts(work_h, tile):
            for x in _tile_starts(work_w, tile):
                for box in hits(x, y, tile, required - _DOUBTFUL_MARGIN):
                    clear = box.score >= required and divisor != _UNSURE_DIVISOR
                    (sure if clear else doubtful).append(box)

    found = _merge_boxes(sure)
    for box in _merge_boxes(doubtful):
        if (not any(_same_face(box, known) for known in found)
                and _second_look(detector, rgb, box) >= required - _SECOND_LOOK_MARGIN):
            found.append(box)
    return [replace(b, close=any(_same_face(b, seen) for seen in whole))
            for b in _merge_boxes(found)]


# A face at least this fraction of the largest face's area is a subject of the
# photo; anything smaller is a bystander.
_PRIMARY_AREA_FRACTION = 0.25


def _primary_faces(boxes: list[FaceBox]) -> list[FaceBox]:
    if not boxes:
        return []
    bar = max(b.area for b in boxes) * _PRIMARY_AREA_FRACTION
    return [b for b in boxes if b.area >= bar]


def _compute_isolation(face_areas: list[float]) -> float:
    """Compute subject isolation score from face area distribution.

    Returns 1.0 for clean compositions (single face or uniform group).
    Returns < 1.0 when small background faces are present alongside
    larger primary subjects.
    """
    if len(face_areas) <= 1:
        return 1.0

    largest = max(face_areas)
    primary_area = sum(a for a in face_areas if a >= largest * _PRIMARY_AREA_FRACTION)
    total_area = sum(face_areas)

    return round(primary_area / total_area, 4) if total_area > 0 else 1.0


def _compute_expression_naturalness(blendshapes) -> float:
    """Compute expression naturalness score (0.0-1.0) from 52 blendshapes.

    Penalizes awkward/unflattering expressions:
    - eyeSquint: squinting into sun
    - mouthFrown: sad/angry expression
    - jawOpen: mid-speech, yawning
    - mouthFunnel: "O" mouth (surprised)
    - browDown: furrowed brow (concerned)

    Returns 1.0 for natural, relaxed expressions; lower for awkward ones.
    """
    try:
        # Extract relevant blendshapes (by index)
        eye_squint_left = blendshapes[19].score if len(blendshapes) > 19 else 0.0
        eye_squint_right = blendshapes[20].score if len(blendshapes) > 20 else 0.0
        mouth_frown_left = blendshapes[30].score if len(blendshapes) > 30 else 0.0
        mouth_frown_right = blendshapes[31].score if len(blendshapes) > 31 else 0.0
        jaw_open = blendshapes[25].score if len(blendshapes) > 25 else 0.0
        mouth_funnel = blendshapes[32].score if len(blendshapes) > 32 else 0.0
        brow_down_left = blendshapes[1].score if len(blendshapes) > 1 else 0.0
        brow_down_right = blendshapes[2].score if len(blendshapes) > 2 else 0.0

        # Apply penalty formula
        naturalness = 1.0
        naturalness -= 0.08 * (eye_squint_left + eye_squint_right) / 2.0
        naturalness -= 0.10 * (mouth_frown_left + mouth_frown_right) / 2.0
        naturalness -= 0.05 * jaw_open
        naturalness -= 0.04 * mouth_funnel
        naturalness -= 0.03 * max(brow_down_left, brow_down_right)

        # Clamp to [0.0, 1.0]
        return max(0.0, min(1.0, naturalness))

    except (IndexError, AttributeError) as e:
        log.warning("Failed to compute expression naturalness: %s", e)
        return 0.0


def _compute_head_pose_frontal(matrix) -> float:
    """Compute head pose frontal score (0.0-1.0) from transformation matrix.

    Penalizes extreme angles:
    - yaw: left/right turn (0° ideal, -90/+90 bad)
    - pitch: up/down tilt (0° ideal, -90/+90 bad)
    - roll: head tilt (0° ideal, ±180 bad)

    Returns 1.0 for frontal faces; lower for profile/extreme angles.
    """
    try:
        # Extract 3x3 rotation matrix from 4x4 transformation matrix
        R = np.array(matrix)[:3, :3]
        rotation = Rotation.from_matrix(R)
        yaw, pitch, roll = rotation.as_euler('yxz', degrees=True)

        # Apply penalty formula
        frontal = 1.0
        frontal -= 0.015 * abs(yaw)
        frontal -= 0.010 * abs(pitch)
        frontal -= 0.012 * abs(roll)

        # Clamp to [0.0, 1.0]
        return max(0.0, min(1.0, frontal))

    except (ValueError, IndexError) as e:
        log.warning("Failed to compute head pose frontal: %s", e)
        return 0.0


def _summarize_faces(boxes: list[FaceBox], shape) -> tuple[int, float, str, float]:
    """(face_count, face_area_ratio, face_distance, subject_isolation) for a photo."""
    if not boxes:
        return 0, 0.0, "none", 0.0
    areas = [b.area for b in boxes]
    return (
        len(boxes),
        round(sum(areas) / float(shape[0] * shape[1]), 4),
        "close" if any(b.close for b in boxes) else "far",
        _compute_isolation(areas),
    )


def detect_faces(filepath: str, rgb=None) -> tuple[int, float, str, float]:
    """Find the faces in a photo and summarize them.

    Pass a pre-decoded RGB array as ``rgb`` to reuse a decode the caller
    already did (PERF-03); otherwise the image is read from ``filepath``.

    Returns:
        (face_count, face_area_ratio, face_distance, subject_isolation)
        face_distance: "close" if a face is big enough for the whole-photo pass,
                       "far" if only the tiled passes found faces,
                       "none" if no faces were found.
        subject_isolation: 1.0 for clean compositions, < 1.0 when
                          small background faces dilute the primary subject.
                          0.0 when no faces found.
    """
    try:
        if rgb is None:
            img = read_image(filepath)
            if img is None:
                log.warning("Cannot read image for face detection: %s", filepath)
                return 0, 0.0, "none", 0.0
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        return _summarize_faces(find_faces(rgb), rgb.shape)
    except Exception as e:
        log.warning("Face detection failed for %s: %s", filepath, e)
        return 0, 0.0, "none", 0.0


def _get_landmarker():
    """Get or create this thread's FaceLandmarker for expression analysis."""
    landmarker = getattr(_thread_local, "landmarker", None)
    if landmarker is None:
        mp = load_mediapipe()
        model_path = _get_model_path("landmarker")
        opts = mp.tasks.vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=model_path),
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
            num_faces=5,
        )
        landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(opts)
        _thread_local.landmarker = landmarker
        with _instances_lock:
            _instances.append(landmarker)
    return landmarker


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _worst_leaning(values: list[float], weight: float = 0.7) -> float:
    """Blend toward the minimum so one bad face is felt in a group shot.

    A pure minimum lets a single noisy detection collapse an otherwise
    great photo; a pure mean lets one person blinking hide behind four
    open-eyed faces. Leaning 70% toward the worst face splits the
    difference — a closed-eye meaningfully drags the score without a lone
    false blink tanking it.
    """
    if not values:
        return 0.0
    return weight * min(values) + (1.0 - weight) * _mean(values)


def _extract_blendshape_scores(face_blendshapes, facial_transformation_matrixes=None) -> tuple[float, float, float, float]:
    """Extract aggregate expression scores and head pose from blendshapes.

    Every signal (eyes-open, smile, naturalness, pose) is aggregated toward
    the worst face, so in a group shot one blink / frown / turn-away drags the
    score down instead of being averaged away. Single-face photos are
    unaffected (worst == mean for one value).

    Returns:
        (eyes_open, smile, expression_naturalness, head_pose_frontal)
    """
    eyes_values: list[float] = []
    smile_values: list[float] = []
    naturalness_values: list[float] = []
    frontal_values: list[float] = []

    for i, face_shapes in enumerate(face_blendshapes):
        # Eyes open = 1.0 - blink (blink 0=open, 1=closed)
        blink_left = face_shapes[9].score if len(face_shapes) > 9 else 0.0
        blink_right = face_shapes[10].score if len(face_shapes) > 10 else 0.0
        eyes_open = 1.0 - (blink_left + blink_right) / 2.0
        eyes_values.append(max(0.0, eyes_open))

        # Smile = average of left and right
        smile_left = face_shapes[44].score if len(face_shapes) > 44 else 0.0
        smile_right = face_shapes[45].score if len(face_shapes) > 45 else 0.0
        smile_values.append((smile_left + smile_right) / 2.0)

        # Expression naturalness
        naturalness_values.append(_compute_expression_naturalness(face_shapes))

        # Head pose frontal (if matrices available)
        if facial_transformation_matrixes and i < len(facial_transformation_matrixes):
            frontal_values.append(
                _compute_head_pose_frontal(facial_transformation_matrixes[i])
            )

    # All four signals lean to the WORST face (O5): in a group shot one person
    # frowning, blinking, or turned away should drag the score down, not be
    # averaged into invisibility. Single-face photos are unaffected (worst==mean
    # for one value).
    return (
        round(_worst_leaning(eyes_values), 4),
        round(_worst_leaning(smile_values), 4),
        round(_worst_leaning(naturalness_values), 4),
        round(_worst_leaning(frontal_values), 4) if facial_transformation_matrixes else 0.0,
    )


_CROP_SIZE = 512    # small face crops are enlarged to this for the landmarker


def _central_face(face_landmarks) -> int:
    """Index of the face nearest the middle of a crop (a neighbour may be in it too)."""
    def distance(landmarks) -> float:
        cx = sum(p.x for p in landmarks) / len(landmarks)
        cy = sum(p.y for p in landmarks) / len(landmarks)
        return (cx - 0.5) ** 2 + (cy - 0.5) ** 2
    return min(range(len(face_landmarks)), key=lambda i: distance(face_landmarks[i]))


def _analyze_face(rgb, box: FaceBox, landmarker):
    """Expression scores for one face, or None if its features can't be read
    (turned away, covered, too blurred)."""
    mp = load_mediapipe()

    crop = _square_around(rgb, box, 2.0, cv2.BORDER_REPLICATE)
    if crop is None:
        return None
    if crop.shape[0] < _CROP_SIZE:
        crop = cv2.resize(crop, (_CROP_SIZE, _CROP_SIZE), interpolation=cv2.INTER_CUBIC)

    result = landmarker.detect(
        mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(crop)))
    if not result.face_blendshapes:
        return None
    i = _central_face(result.face_landmarks)
    matrices = result.facial_transformation_matrixes
    return result.face_blendshapes[i], matrices[i] if matrices else None


def _read_features(rgb, boxes: list[FaceBox]) -> list:
    """What the landmarker says about each face, None where it could not read one."""
    landmarker = _get_landmarker()
    return [_analyze_face(rgb, box, landmarker) for box in boxes]


def _combine_readings(readings: list) -> tuple[float, float, float, float]:
    """(eyes_open, smile, expression_naturalness, head_pose_frontal) over several faces."""
    read = [r for r in readings if r is not None]
    if not read:
        return 0.0, 0.0, 0.0, 0.0
    return _extract_blendshape_scores(
        [shapes for shapes, _ in read],
        [matrix for _, matrix in read if matrix is not None])


def _describe_faces(boxes: list[FaceBox], shape, main: list[FaceBox],
                    sharpness: list[float], readings: list) -> tuple[Face, ...]:
    """The record kept of each face, passers-by included: one may be the user's family."""
    h, w = shape[:2]
    faces = []
    for box, sharp, reading in zip(boxes, sharpness, readings):
        eyes = smile = frontal = None
        if reading is not None:
            eyes, smile, _, frontal = _combine_readings([reading])
        faces.append(Face(
            round(box.x / w, 4), round(box.y / h, 4), round(box.width / w, 4), round(box.height / h, 4),
            main=box in main, sharpness=round(sharp, 1),
            eyes_open=eyes, smile=smile, frontal=frontal))
    return tuple(faces)


# Where the right eye, left eye, nose tip and mouth must be for the matching model,
# in its 112-pixel picture (the mouth is the middle of its two mouth corners).
_MATCH_SIZE = 112
_MATCH_POINTS = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [56.1397, 92.2848]])


def _get_matcher():
    """Get or create this thread's face-matching model."""
    matcher = getattr(_thread_local, "matcher", None)
    if matcher is None:
        with open(_matcher_path(), "rb") as f:     # by content: OpenCV can't open every path
            model = np.frombuffer(f.read(), np.uint8)
        matcher = cv2.FaceRecognizerSF.create("onnx", model, np.zeros(0, np.uint8))
        _thread_local.matcher = matcher
    return matcher


def _centred_points(detector, rgb, box: FaceBox):
    """Eye, nose and mouth positions read from a crop centred on the face, or None.

    They are steadier than those from an arbitrary tile: with them 96% of the pairs
    of one person scored clear of all strangers, with the tile's own points 89%.
    """
    crop = _square_around(rgb, box, 2.0, cv2.BORDER_CONSTANT)
    if crop is None:
        return None
    size, side = _SECOND_LOOK_SIZE, crop.shape[0]
    small = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA)
    central = [hit for hit in _detect_region(detector, small, 0, 0, size)
               if len(hit[5]) == 4 and max(abs(hit[0] + hit[2] / 2 - size / 2),
                                           abs(hit[1] + hit[3] / 2 - size / 2)) < 0.15 * size]
    if not central:
        return None
    left = int(box.x + box.width / 2 - max(box.width, box.height))
    top = int(box.y + box.height / 2 - max(box.width, box.height))
    points = max(central, key=lambda hit: hit[4])[5]
    return np.array(points) * side / size + (left, top)


def _upright_face(bgr, points):
    """The face turned, scaled and cut out the way the matching model expects."""
    centre = points.mean(axis=0)
    reach = max(np.ptp(points[:, 0]), np.ptp(points[:, 1]), 4.0) * 2.5
    left, top = np.maximum(0, centre - reach).astype(int)
    part = bgr[top:int(centre[1] + reach), left:int(centre[0] + reach)]
    if part.size == 0:
        return None
    # Shrink a big face by averaging first: warping alone would skip most of its pixels.
    scale = min(1.0, 300 / max(part.shape[:2]))
    if scale < 1.0:
        part = cv2.resize(part, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    points = (points - (left, top)) * scale

    # Least-squares turn, scale and shift onto the expected positions.
    rows, wanted = [], []
    for (x, y), (u, v) in zip(points, _MATCH_POINTS):
        rows += [[x, -y, 1, 0], [y, x, 0, 1]]
        wanted += [u, v]
    a, b, dx, dy = np.linalg.lstsq(np.array(rows), np.array(wanted), rcond=None)[0]
    return cv2.warpAffine(part, np.array([[a, -b, dx], [b, a, dy]]), (_MATCH_SIZE, _MATCH_SIZE))


def make_face_prints(bgr, rgb, boxes: list[FaceBox]) -> np.ndarray:
    """One print of 128 numbers per face; all zeros for a face that can't be described.

    Prints of the same person are alike (see app/core/people.py). They identify
    people, so they are stored on this PC only and never logged or exported.
    """
    detector, matcher = _get_detector(), _get_matcher()
    prints = np.zeros((len(boxes), 128), dtype=np.float32)
    for i, box in enumerate(boxes):
        points = _centred_points(detector, rgb, box)
        face = _upright_face(bgr, points) if points is not None else None
        if face is not None:
            vector = matcher.feature(face).reshape(-1)
            prints[i] = vector / max(float(np.linalg.norm(vector)), 1e-9)
    return prints


def read_face_prints(filepath: str, faces: tuple[Face, ...]) -> bytes:
    """The prints of faces found in an earlier scan, as stored in the session."""
    if is_video(filepath):
        return _read_video_prints(filepath, faces)
    img = read_image(filepath)
    if img is None or not faces:
        return b""
    return _prints_of(img, faces).tobytes()


def _prints_of(img, faces: Iterable[Face]) -> np.ndarray:
    h, w = img.shape[:2]
    boxes = [FaceBox(f.x * w, f.y * h, f.width * w, f.height * h, 1.0, False) for f in faces]
    return make_face_prints(img, cv2.cvtColor(img, cv2.COLOR_BGR2RGB), boxes)


def _read_video_prints(filepath: str, faces: tuple[Face, ...]) -> bytes:
    prints = np.zeros((len(faces), 128), dtype=np.float32)
    for at in dict.fromkeys(face.at for face in faces):
        frame = video.read_frame(filepath, at)
        here = [i for i, face in enumerate(faces) if face.at == at]
        if frame is not None:
            prints[here] = _prints_of(frame, [faces[i] for i in here])
    return prints.tobytes()


def analyze_expressions(filepath: str, rgb=None, boxes=None) -> tuple[float, float, float, float]:
    """Analyze face expressions and head pose.

    Every subject's face is cropped and read on its own, however many there are.
    Bystanders (see _primary_faces) are left out: these signals lean to the
    worst face, and a passer-by blinking must not sink the photo.

    Pass a pre-decoded RGB array as ``rgb`` and the faces already found as
    ``boxes`` to reuse the caller's work (PERF-03).

    Returns:
        (eyes_open, smile, expression_naturalness, head_pose_frontal)
        All scores in range [0.0, 1.0], leaning to the worst face.
        Returns (0.0, 0.0, 0.0, 0.0) on error or if no face could be read.
    """
    try:
        if rgb is None:
            img = read_image(filepath)
            if img is None:
                return 0.0, 0.0, 0.0, 0.0
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        if boxes is None:
            boxes = find_faces(rgb)
        if not boxes:
            return 0.0, 0.0, 0.0, 0.0

        return _combine_readings(_read_features(rgb, _primary_faces(boxes)))

    except Exception as e:
        log.warning("Expression analysis failed for %s: %s", filepath, e)
        return 0.0, 0.0, 0.0, 0.0


def analyze_photo(filepath: str, with_prints: bool = False) -> dict:
    """Detect faces and (if any) analyze expressions for one photo.

    `with_prints` also describes each face for telling people apart; only asked for
    once the user has told the app who their family is.

    The unit of work for the parallel face phase — self-contained and
    thread-safe (each thread uses its own detector/landmarker), so it can
    run in a ThreadPoolExecutor. Expression analysis is skipped when no
    face is found, sparing the expensive landmarker on scenery shots.

    Decodes the image and finds its faces once, and reuses both for expression
    analysis (PERF-03).
    """
    if is_video(filepath):
        return _analyze_video(filepath, with_prints)
    return _analyze_picture(read_image(filepath), filepath, with_prints)


# Below this two faces in a video are taken for two people. One person's faces in one
# light are more alike; a second entry of somebody costs nothing but a little time.
_SAME_IN_VIDEO = 0.36


def _analyze_video(filepath: str, with_prints: bool) -> dict:
    """The frame of a video in which people look best stands for it. Whoever is only
    seen in other frames is added to its faces, so the user's family is found there too."""
    tell_apart = with_prints or can_match_faces()
    looks = []
    for _, at, frame in video.frames(filepath):
        look = _analyze_picture(frame, filepath, tell_apart)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        look["still_at"] = at
        look["faces"] = tuple(replace(face, at=at) for face in look["faces"])
        looks.append((compute_quality_score(
            frame_sharpness(gray), float(gray.mean()), look["face_count"], look["eyes_open"], look["smile"],
            look["subject_isolation"], look["expression_naturalness"], look["head_pose_frontal"],
            look["face_sharpness"]), -at, look))
    with_faces = [entry for entry in looks if entry[2]["face_count"] > 0]
    if not with_faces:
        nobody = _analyze_picture(None, filepath, False)
        return nobody | ({"still_at": max(looks)[2]["still_at"]} if looks else {})
    ranked = [look for _, _, look in sorted(with_faces, key=lambda entry: entry[:2], reverse=True)]
    best = ranked[0]
    faces, prints = list(best["faces"]), np.frombuffer(best["face_prints"], np.float32).reshape(-1, 128)
    if tell_apart and len(prints) == len(faces):
        for look in ranked[1:]:
            theirs = np.frombuffer(look["face_prints"], np.float32).reshape(-1, 128)
            for face, vector in zip(look["faces"], theirs):
                if face.main and vector.any() and float((prints @ vector).max(initial=0.0)) < _SAME_IN_VIDEO:
                    faces.append(face)
                    prints = np.vstack([prints, vector])
    return best | {"faces": tuple(faces), "face_prints": prints.tobytes() if with_prints else b""}


def _analyze_picture(img, filepath: str, with_prints: bool) -> dict:
    result = {
        "face_count": 0,
        "face_area_ratio": 0.0,
        "face_distance": "none",
        "subject_isolation": 0.0,
        "eyes_open": 0.0,
        "smile": 0.0,
        "expression_naturalness": 0.0,
        "head_pose_frontal": 0.0,
        "face_sharpness": 0.0,
        "faces": (),
        "face_prints": b"",
    }
    if img is None or img.shape[0] == 0 or img.shape[1] == 0:
        return result
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

    try:
        boxes = find_faces(rgb)
    except Exception as e:
        log.warning("Face detection failed for %s: %s", filepath, e)
        return result
    face_count, area, dist, isolation = _summarize_faces(boxes, rgb.shape)
    result["face_count"] = face_count
    result["face_area_ratio"] = area
    result["face_distance"] = dist
    result["subject_isolation"] = isolation
    if face_count > 0:
        main = _primary_faces(boxes)
        readings = [None] * len(boxes)
        try:
            readings = _read_features(rgb, boxes)
            eyes, smile, natural, frontal = _combine_readings(
                [reading for box, reading in zip(boxes, readings) if box in main])
            result["eyes_open"] = eyes
            result["smile"] = smile
            result["expression_naturalness"] = natural
            result["head_pose_frontal"] = frontal
        except Exception as e:
            log.warning("Expression analysis failed for %s: %s", filepath, e)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        sharpness = [one_face_sharpness(gray, box) for box in boxes]
        result["face_sharpness"] = average_face_sharpness(
            main, [sharp for box, sharp in zip(boxes, sharpness) if box in main])
        result["faces"] = _describe_faces(boxes, rgb.shape, main, sharpness, readings)
        if with_prints:
            try:
                result["face_prints"] = make_face_prints(img, rgb, boxes).tobytes()
            except Exception as e:
                log.warning("Describing faces failed for %s: %s", filepath, e)
    return result


def check_face_tools() -> None:
    """Raises if faces can't be read on this PC or in this package.

    A single photo that fails is only logged, so without this a missing part looks like
    a folder in which nobody is in any photo.
    """
    blank = np.full((256, 256, 3), 128, np.uint8)
    _detect_region(_get_detector(), blank, 0, 0, 256)
    mp = load_mediapipe()
    _get_landmarker().detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=blank))
    if can_match_faces():
        _get_matcher()


def cleanup():
    """Release all model resources across every thread that created one."""
    with _instances_lock:
        instances = list(_instances)
        _instances.clear()
    for resource in instances:
        try:
            resource.close()
        except Exception:
            log.debug("Error closing a face model resource (ignored)")
    # Drop this thread's references; other threads' locals are cleared when
    # their thread ends. Instances are already closed above.
    _thread_local.detector = None
    _thread_local.landmarker = None
    _thread_local.matcher = None
