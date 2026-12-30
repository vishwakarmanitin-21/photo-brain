"""Data models for PhotoBrain."""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from app.util.paths import is_video

# Photos whose fingerprints differ by at most this many of 64 bits are near-duplicates.
DEFAULT_PHASH_THRESHOLD = 11


class Verdict(Enum):
    KEEP = "KEEP"
    ARCHIVE = "ARCHIVE"
    DELETE = "DELETE"
    REVIEW = "REVIEW"


class DupType(Enum):
    NONE = "none"
    EXACT = "exact"
    NEAR = "near"


class FaceDistance(Enum):
    NONE = "none"       # no faces detected
    CLOSE = "close"     # faces detected by short-range model (within ~2m)
    FAR = "far"         # faces detected only by full-range model (distant)


class SessionStatus(Enum):
    NEW = "NEW"
    SCANNING = "SCANNING"
    SCANNED = "SCANNED"
    REVIEWING = "REVIEWING"
    APPLIED = "APPLIED"


@dataclass(frozen=True)
class Face:
    """One face in a photo. Its position is in fractions of the upright picture."""
    x: float
    y: float
    width: float
    height: float
    main: bool = False                  # a subject of the photo, not a passer-by
    sharpness: float = 0.0              # 0 = not measured
    eyes_open: Optional[float] = None   # None = its features could not be read
    smile: Optional[float] = None
    frontal: Optional[float] = None
    at: float = 0.0                     # seconds into a video; 0 in a photo


@dataclass
class Photo:
    """A photo, or a video: then its best frame stands for it."""
    id: str
    filepath: str
    filename: str
    file_size: int
    sha256: Optional[str] = None
    phash: Optional[str] = None
    sharpness: float = 0.0
    brightness: float = 0.0
    quality_score: float = 0.0
    cluster_id: Optional[str] = None
    verdict: Verdict = Verdict.REVIEW
    dup_type: DupType = DupType.NONE
    user_override: bool = False
    thumb_path: Optional[str] = None
    scan_order: int = 0
    face_count: int = 0
    face_area_ratio: float = 0.0
    face_distance: FaceDistance = FaceDistance.NONE
    eyes_open_score: float = 0.0
    smile_score: float = 0.0
    subject_isolation: float = 0.0
    expression_naturalness: float = 0.0
    head_pose_frontal: float = 0.0
    face_sharpness: float = 0.0     # focus on the main faces; 0 = not measured
    faces: tuple[Face, ...] = ()    # each face on its own, most certain first
    # 128 numbers per face, only on its way from the scan to the database: they
    # identify people, so they are not loaded with the photo and never printed.
    face_prints: bytes = field(default=b"", repr=False, compare=False)
    exif_datetime: Optional[str] = None
    event_id: Optional[str] = None
    duration: float = 0.0           # of a video, in seconds
    still_at: float = 0.0           # where in a video the frame shown for it is
    clutter: float = 0.0            # how surely it is a screenshot, page or graphic; 0 = a photo
    # Fingerprints of more of a video's frames, only on their way to the grouping.
    other_hashes: tuple[str, ...] = field(default=(), repr=False, compare=False)

    @property
    def is_video(self) -> bool:
        return is_video(self.filepath)

    @property
    def picture_at(self) -> Optional[float]:
        """For opening its picture: seconds into a video, None for a photo."""
        return self.still_at if self.is_video else None


@dataclass
class Cluster:
    id: str
    label: str
    representative_photo_id: Optional[str] = None
    member_count: int = 0
    keep_count: int = 0
    delete_count: int = 0
    is_exact_dup_group: bool = False
    reviewed: bool = False
    applied: bool = False


@dataclass
class SessionState:
    id: str
    source_folder: str
    status: SessionStatus = SessionStatus.NEW
    created_at: str = ""
    updated_at: str = ""
    total_files: int = 0
    scanned_files: int = 0
    phash_threshold: int = DEFAULT_PHASH_THRESHOLD
    keep_per_cluster: int = 2
    last_apply_log: Optional[str] = None
    event_gap_hours: float = 4.0
    face_detection_enabled: bool = True


@dataclass
class Event:
    id: str
    label: str
    start_datetime: Optional[str] = None
    end_datetime: Optional[str] = None
    photo_count: int = 0


@dataclass
class ApplyLogEntry:
    photo_id: str
    original_path: str
    destination_path: str
    verdict: str
    dup_type: str
    destination_folder: str
    cluster_id: str
    timestamp: str
    db_id: Optional[int] = None  # apply_log rowid; set when journaled/loaded
