"""Persistent application preferences (UX-13).

A thin, typed wrapper over QSettings so window geometry, scan defaults, and
review preferences survive across launches instead of resetting every time.
QSettings resolves to the registry on Windows using the org/app names set in
app.main, so no file path handling is needed here.
"""
from PySide6.QtCore import QSettings


def _to_bool(value, default: bool) -> bool:
    # QSettings may hand back a real bool or the strings "true"/"false".
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _to_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class AppSettings:
    # Keys
    K_GEOMETRY = "window/geometry"
    K_THRESHOLD = "scan/threshold"
    K_KEEP = "scan/keep_per_cluster"
    K_EVENT_GAP = "scan/event_gap_hours"
    K_FACES = "scan/face_detection"
    K_FACE_CONF = "scan/face_min_confidence"
    K_ZOOM = "review/zoom"
    K_HIDE_SINGLETONS = "review/hide_singletons"
    K_AMOUNT = "final_check/amount"
    K_COUNT = "final_check/count"
    K_COUNT_SESSION = "final_check/count_session"
    K_ONLY_FAMILY = "final_check/only_family"
    K_CHECK_ZOOM = "final_check/zoom"
    K_VIDEOS = "scan/videos"
    K_SORT_ARRANGE = "sorting/arrange"
    K_COPY_ARRANGE = "copying/arrange"
    K_COPY_TARGET = "copying/target"
    K_LAST_FOLDER = "start/last_folder"

    def __init__(self, settings: QSettings | None = None):
        self._s = settings or QSettings()

    # ── The folder worked on last ──
    def save_last_folder(self, folder: str) -> None:
        self._s.setValue(self.K_LAST_FOLDER, folder)

    def last_folder(self) -> str:
        return str(self._s.value(self.K_LAST_FOLDER) or "")

    # ── Window geometry ──
    def save_geometry(self, data) -> None:
        self._s.setValue(self.K_GEOMETRY, data)

    def geometry(self):
        return self._s.value(self.K_GEOMETRY)

    # ── Scan defaults ──
    def threshold(self, default: int) -> int:
        return _to_int(self._s.value(self.K_THRESHOLD), default)

    def keep_per_cluster(self, default: int) -> int:
        return _to_int(self._s.value(self.K_KEEP), default)

    def event_gap_hours(self, default: float) -> float:
        return _to_float(self._s.value(self.K_EVENT_GAP), default)

    def face_detection(self, default: bool) -> bool:
        return _to_bool(self._s.value(self.K_FACES), default)

    def face_min_confidence(self, default: float) -> float:
        return _to_float(self._s.value(self.K_FACE_CONF), default)

    def save_scan_defaults(self, threshold: int, keep: int,
                           event_gap: float, faces: bool,
                           face_min_confidence: float = 0.5) -> None:
        self._s.setValue(self.K_THRESHOLD, int(threshold))
        self._s.setValue(self.K_KEEP, int(keep))
        self._s.setValue(self.K_EVENT_GAP, float(event_gap))
        self._s.setValue(self.K_FACES, bool(faces))
        self._s.setValue(self.K_FACE_CONF, float(face_min_confidence))

    def with_videos(self) -> bool:
        """Whether a scan sorts the videos of a folder too."""
        return _to_bool(self._s.value(self.K_VIDEOS), True)

    def save_with_videos(self, value: bool) -> None:
        self._s.setValue(self.K_VIDEOS, bool(value))

    # ── Final check ──
    def amount(self, default: str) -> str:
        """How much to keep: a value of app.core.auto_shortlist.Amount."""
        return str(self._s.value(self.K_AMOUNT) or default)

    def save_amount(self, value: str) -> None:
        self._s.setValue(self.K_AMOUNT, value)

    def count(self, session_id: str) -> int:
        """How many photos to keep in this folder, or 0 if no number was chosen for it."""
        same = str(self._s.value(self.K_COUNT_SESSION) or "") == session_id
        return max(0, _to_int(self._s.value(self.K_COUNT), 0)) if same else 0

    def save_count(self, session_id: str, value: int) -> None:
        self._s.setValue(self.K_COUNT, int(value))
        self._s.setValue(self.K_COUNT_SESSION, session_id)

    def only_family(self) -> bool:
        """Whether only photos of the user's family are kept."""
        return _to_bool(self._s.value(self.K_ONLY_FAMILY), False)

    def save_only_family(self, value: bool) -> None:
        self._s.setValue(self.K_ONLY_FAMILY, bool(value))

    def check_zoom(self) -> int:
        """How large everything on the final check is, in percent."""
        return _to_int(self._s.value(self.K_CHECK_ZOOM), 100)

    def save_check_zoom(self, percent: int) -> None:
        self._s.setValue(self.K_CHECK_ZOOM, int(percent))

    # ── Sorting and copying ──
    def sort_arrange(self, default: str) -> str:
        """How sorted photos are put into folders: a value of app.core.arrange.Arrange."""
        return str(self._s.value(self.K_SORT_ARRANGE) or default)

    def save_sort_arrange(self, value: str) -> None:
        self._s.setValue(self.K_SORT_ARRANGE, value)

    def copy_arrange(self, default: str) -> str:
        return str(self._s.value(self.K_COPY_ARRANGE) or default)

    def copy_target(self) -> str:
        """Where photos were copied to last."""
        return str(self._s.value(self.K_COPY_TARGET) or "")

    def save_copying(self, arrange: str, target: str) -> None:
        self._s.setValue(self.K_COPY_ARRANGE, arrange)
        self._s.setValue(self.K_COPY_TARGET, target)

    # ── Review preferences ──
    def zoom(self, default: int) -> int:
        return _to_int(self._s.value(self.K_ZOOM), default)

    def save_zoom(self, value: int) -> None:
        self._s.setValue(self.K_ZOOM, int(value))

    def hide_singletons(self, default: bool) -> bool:
        return _to_bool(self._s.value(self.K_HIDE_SINGLETONS), default)

    def save_hide_singletons(self, value: bool) -> None:
        self._s.setValue(self.K_HIDE_SINGLETONS, bool(value))
