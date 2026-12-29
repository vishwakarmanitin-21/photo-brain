"""Review view — cluster list + thumbnail grid with keyboard shortcuts."""
import os
import logging
import math
from collections import OrderedDict

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QListWidget,
    QListWidgetItem, QScrollArea, QGridLayout, QLabel, QFrame,
    QPushButton, QSizePolicy, QComboBox, QApplication, QSlider, QCheckBox,
    QLineEdit, QMessageBox, QFileDialog,
)
from PySide6.QtCore import (
    Signal, Qt, Slot, QPoint, QTimer, QObject, QEvent,
)
from PySide6.QtGui import (
    QPixmap, QKeySequence, QColor, QShortcut, QCursor,
)

from app.core.models import Photo, Cluster, Event, Verdict, DupType, FaceDistance
from app.core.scoring import is_low_quality
from app.ui.dialogs import ShortcutsHelpDialog, run_with_progress
from app.core.auto_shortlist import Suggestion, explain
from app.ui.compare_dialog import CompareDialog
from app.ui.theme import VERDICT_LABEL
from app.ui.photo_viewer import PhotoViewer
from app.ui.wrap_layout import WrapLayout
from app.ui.image_loading import load_bounded_pixmap  # shared, upright, any format

# Single source of truth for the review shortcuts — used to bind them AND
# to populate the discoverable help dialog, so the two never drift.
REVIEW_SHORTCUTS = [
    ("K", "Keep the selected photo"),
    ("A", "Set the selected photo aside"),
    ("D / Del", "Delete the selected photo (to Recycle Bin)"),
    ("R", "Reset the selected photo to undecided"),
    ("C", "Compare side by side: the selected photos, or this group (up to 8)"),
    ("Space / Enter / double-click", "View the photo full size — zoom to 100%, pan, ←/→, K/A/D"),
    ("Ctrl / Shift + click", "Select several photos; K/A/D then applies to all"),
    ("← / →", "Previous / next photo in the grid"),
    ("↑ / ↓", "Move up / down a row in the photo grid"),
    ("↑ / ↓ (in the group list)", "Previous / next group"),
    ("Ctrl+↑ / Ctrl+↓", "Previous / next group, from anywhere"),
    ("J / PageDown / PageUp", "Next / previous group"),
    ("Tab / Shift+Tab", "Move focus between the filters, group list and grid"),
    ("Ctrl+Z", "Undo your last decision"),
    ("Ctrl+Shift+Z", "Undo the last Apply (restore moved files)"),
    ("+ / − / 0", "Zoom in / out / reset"),
    ("Ctrl + mouse wheel", "Make the photo tiles bigger / smaller"),
    ("Alt + hover", "Full-size preview of a photo"),
    ("Ctrl+Enter", "Apply all changes"),
    ("F1 / ?", "Show this shortcuts list"),
]


class _ResizeWatcher(QObject):
    """Calls `callback` whenever the watched widget is resized."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self._callback()
        return False


class _CtrlWheelZoom(QObject):
    """Ctrl + mouse wheel over the grid changes the tile size (FEAT-07);
    a plain wheel still scrolls."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            steps = event.angleDelta().y() / 120
            if steps:
                self._callback(steps)
            return True
        return False


class _KeyPassthroughGuard(QObject):
    """Stops the view-wide single-key shortcuts from stealing keys that the
    focused control needs for its own navigation.

    Qt asks the focused widget — via a ShortcutOverride event — whether it
    wants a key before firing a matching shortcut. QLineEdit already claims
    printable keys (so the search box was fine), but QComboBox and
    QListWidget do not. That let the review's arrow shortcuts swallow group-
    list navigation and, worse, let "D" fire a DELETE while the user was
    merely changing a dropdown. Accepting the override here delivers the key
    to the control instead of the shortcut.

    Modifier combos (Ctrl+Z, Ctrl+Enter, Ctrl+arrows) are never claimed, so
    they keep working from anywhere.
    """

    def __init__(self, keys=(), claim_text_keys: bool = False, parent=None):
        super().__init__(parent)
        self._keys = set(keys)
        self._claim_text_keys = claim_text_keys

    def eventFilter(self, obj, event):
        if event.type() == QEvent.ShortcutOverride:
            if event.modifiers() & (
                Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier
            ):
                return False  # global combos stay global
            if event.key() in self._keys:
                event.accept()
                return True
            if self._claim_text_keys and event.text().isalnum():
                event.accept()  # type-to-search, never a verdict
                return True
        return False


# Keys a list/combo needs for its own navigation.
_NAV_KEYS = (
    Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End,
    Qt.Key_PageUp, Qt.Key_PageDown,
)
# Space/Enter open the full-size viewer from the grid; a focused dropdown or
# the search box needs them for itself (open the list, confirm the search).
_ACTIVATE_KEYS = (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter)

log = logging.getLogger("photobrain.review_view")

# Zoom configuration
MIN_THUMB_SIZE = 120  # Minimum thumbnail size
MAX_THUMB_SIZE = 800  # Maximum thumbnail size
BASE_THUMB_SIZE = 180  # Base display size (middle of range)
THUMB_DISPLAY_SIZE = 180  # Keep for backward compatibility
# Pixel size of the cached thumbnails (core THUMB_SIZE). A tile needing more
# SCREEN pixels than this (its size x the display's scale factor) loads a zoom
# preview instead of stretching the thumbnail (UX-19).
THUMB_CACHE_SIZE = 320

# Zoom previews come in fixed pixel steps, not one per slider position: each
# step is decoded once and reused across nearby zoom levels, and the preview
# cache holds a handful of sizes per photo instead of dozens (PERF-09).
PREVIEW_STEPS = (480, 800, 1200, 1600, 2400)


def preview_step(pixels: int) -> int:
    """Smallest preview step with at least `pixels` on its long side."""
    return next((s for s in PREVIEW_STEPS if s >= pixels), PREVIEW_STEPS[-1])


def screen_pixels(widget, logical: int) -> int:
    """Device pixels needed to draw `logical` points sharply on the widget's
    screen (125% scaling: 180 pt -> 225 px)."""
    return math.ceil(logical * max(1.0, widget.devicePixelRatioF()))

# Colors
COLOR_KEEP = "#4CAF50"
COLOR_ARCHIVE = "#FF9800"
COLOR_DELETE = "#F44336"
COLOR_REVIEW = "#9E9E9E"
COLOR_SELECTED = "#2196F3"

# Colour-independent verdict badge letters (UX-12, colour-blind accessibility)
VERDICT_BADGE_LETTER = {
    Verdict.KEEP: "K",
    Verdict.ARCHIVE: "A",
    Verdict.DELETE: "D",
    Verdict.REVIEW: "?",
}

# Prominent verdict chip text — the at-a-glance decision label on each card.
VERDICT_PILL_TEXT = {
    Verdict.KEEP: "✓ KEEP",
    Verdict.ARCHIVE: "SET ASIDE",
    Verdict.DELETE: "✕ DELETE",
    Verdict.REVIEW: "? UNDECIDED",
}

# Faint whole-card wash so a card reads as its decision colour at a glance.
# Low-alpha over palette(base), so it works in both light and dark themes.
VERDICT_TINT = {
    Verdict.KEEP: "rgba(76,175,80,0.16)",
    Verdict.ARCHIVE: "rgba(255,152,0,0.16)",
    Verdict.DELETE: "rgba(244,67,54,0.18)",
    Verdict.REVIEW: "palette(base)",
}

VERDICT_COLOR = {
    Verdict.KEEP: COLOR_KEEP,
    Verdict.ARCHIVE: COLOR_ARCHIVE,
    Verdict.DELETE: COLOR_DELETE,
    Verdict.REVIEW: COLOR_REVIEW,
}

# Filter constants
FACE_FILTER_ALL = "All Photos"
FACE_FILTER_CLOSE = "Faces (Close-up)"
FACE_FILTER_FAR = "Faces (Distant)"
FACE_FILTER_ANY_FACES = "Has Any Faces"
FACE_FILTER_NO_FACES = "No Faces"
FACE_FILTER_GROUP = "Group Shots (3+)"

EVENT_FILTER_ALL = "All Events"

QUALITY_FILTER_ALL = "All Quality"
QUALITY_FILTER_LOW = "Low Quality"

# Expression filter (O5): isolate people photos by what makes them good/bad.
# All predicates require at least one detected face.
EXPR_FILTER_ALL = "All Expressions"
EXPR_FILTER_SMILING = "Smiling"
EXPR_FILTER_EYES_OPEN = "Eyes open"
EXPR_FILTER_BLINKING = "Blinking / eyes shut"
EXPR_FILTER_LOOKING_AWAY = "Looking away"
EXPR_FILTER_OPTIONS = [
    EXPR_FILTER_ALL, EXPR_FILTER_SMILING, EXPR_FILTER_EYES_OPEN,
    EXPR_FILTER_BLINKING, EXPR_FILTER_LOOKING_AWAY,
]
# Heuristic thresholds on the stored [0,1] per-face signals.
EXPR_SMILE_MIN = 0.5      # smiling if smile_score >= this
EXPR_EYES_OPEN_MIN = 0.6  # eyes clearly open at/above this
EXPR_EYES_SHUT_MAX = 0.5  # blinking/eyes-shut below this
EXPR_FRONTAL_MIN = 0.4    # looking away when head_pose_frontal below this

# Duplicate-type filter (O4): isolate exact byte-identical vs near-duplicate
# vs unique photos. (Multi-photo groups are already isolated by the "Hide
# single photos" checkbox; this splits them by kind.)
DUP_FILTER_ALL = "All"
DUP_FILTER_EXACT = "Exact duplicates"
DUP_FILTER_NEAR = "Near duplicates"
DUP_FILTER_UNIQUE = "Not duplicates"
DUP_FILTER_OPTIONS = [
    DUP_FILTER_ALL, DUP_FILTER_EXACT, DUP_FILTER_NEAR, DUP_FILTER_UNIQUE,
]


def photo_matches_dup(photo, dup_filter: str) -> bool:
    if dup_filter == DUP_FILTER_ALL:
        return True
    if dup_filter == DUP_FILTER_EXACT:
        return photo.dup_type == DupType.EXACT
    if dup_filter == DUP_FILTER_NEAR:
        return photo.dup_type == DupType.NEAR
    if dup_filter == DUP_FILTER_UNIQUE:
        return photo.dup_type == DupType.NONE
    return True


def photo_matches_expression(photo, expr_filter: str) -> bool:
    """True if a photo matches an expression filter. Only photos with a face
    can match a people-expression predicate (a landscape never 'smiles')."""
    if expr_filter == EXPR_FILTER_ALL:
        return True
    if photo.face_count <= 0:
        return False
    if expr_filter == EXPR_FILTER_SMILING:
        return (photo.smile_score or 0.0) >= EXPR_SMILE_MIN
    if expr_filter == EXPR_FILTER_EYES_OPEN:
        return (photo.eyes_open_score or 0.0) >= EXPR_EYES_OPEN_MIN
    if expr_filter == EXPR_FILTER_BLINKING:
        return (photo.eyes_open_score or 0.0) < EXPR_EYES_SHUT_MAX
    if expr_filter == EXPR_FILTER_LOOKING_AWAY:
        return (photo.head_pose_frontal or 0.0) < EXPR_FRONTAL_MIN
    return True

# Sort options for the photo grid (FEAT-05). Each maps to a (key, reverse) pair.
SORT_BEST = "Best first"
SORT_NEWEST = "Newest first"
SORT_OLDEST = "Oldest first"
SORT_LARGEST = "Largest first"
SORT_SMALLEST = "Smallest first"
# People-photo likability sorts (O5): order by the trait that makes a shot of
# people good. Photos with no faces score 0 on these and sink to the bottom.
SORT_SMILING = "Most smiling"
SORT_EYES_OPEN = "Eyes open"
SORT_NATURAL = "Most natural"
SORT_FRONTAL = "Facing camera"
SORT_OPTIONS = [
    SORT_BEST, SORT_NEWEST, SORT_OLDEST, SORT_LARGEST, SORT_SMALLEST,
    SORT_SMILING, SORT_EYES_OPEN, SORT_NATURAL, SORT_FRONTAL,
]

# Trait each people-sort ranks on (highest first).
_PEOPLE_SORT_TRAIT = {
    SORT_SMILING: "smile_score",
    SORT_EYES_OPEN: "eyes_open_score",
    SORT_NATURAL: "expression_naturalness",
    SORT_FRONTAL: "head_pose_frontal",
}

# View scope (O1): review one duplicate group at a time, or the whole batch
# laid out in a single quality order.
VIEW_GROUPS = "Groups"
VIEW_ALL = "All photos (ranked)"
VIEW_OPTIONS = [VIEW_GROUPS, VIEW_ALL]

# Safety cap: the flat all-photos grid renders at most this many widgets at
# once (real batches are a few hundred photos; this only bites pathological
# libraries). When it bites, the lowest-quality tail is what's dropped from
# the grid — it is still counted and still swept by batch actions.
MAX_FLAT_GRID = 600

# Search waits for a pause in typing before filtering: each filter pass
# rebuilds the group list and the grid, so filtering per keystroke made
# typing stall (PERF-07).
SEARCH_DEBOUNCE_MS = 250

# Decoded 200 px thumbnails kept in memory, so switching groups, filters or
# zooming back out re-uses them instead of re-reading every file from disk.
# ~120 KB each; 1,000 covers a full 600-tile flat view with room to spare.
THUMB_MEMORY_CACHE = 1000

# Compare shows photos side by side at a size where focus and eyes can be
# judged; past this many they are too small to compare and slow to open.
MAX_COMPARE = 8


def compare_targets(shown: list, selected_ids: set, view_is_one_group: bool):
    """Which photos Compare should open, plus a note for the user (UX-17).

    Two or more selected photos win; otherwise the current group — but never
    the whole "All photos" view, which can hold 600 photos. Capped at
    MAX_COMPARE, in grid order. Returns ([], reason) when there is nothing
    sensible to compare.
    """
    picked = [p for p in shown if p.id in selected_ids]
    if len(picked) >= 2:
        base = picked
    elif view_is_one_group and len(shown) >= 2:
        base = shown
    elif view_is_one_group:
        return [], "This group has only one photo — nothing to compare."
    else:
        return [], (f"Select 2 to {MAX_COMPARE} photos (Ctrl+click) to compare "
                    "them side by side.")
    if len(base) > MAX_COMPARE:
        return base[:MAX_COMPARE], (
            f"Showing the first {MAX_COMPARE} of {len(base)} photos. "
            "Select the ones you want (Ctrl+click) to choose which.")
    return base, ""


def sort_photos(photos: list, mode: str) -> list:
    """Return photos ordered per the chosen sort mode, filepath as a stable
    tiebreaker so the grid is deterministic (FEAT-05)."""
    if mode == SORT_NEWEST:
        return sorted(photos, key=lambda p: (p.exif_datetime or "", p.filepath),
                      reverse=True)
    if mode == SORT_OLDEST:
        # Missing dates sort last, not first, so undated photos don't masquerade
        # as the oldest.
        return sorted(photos, key=lambda p: (p.exif_datetime or "￿", p.filepath))
    if mode == SORT_LARGEST:
        return sorted(photos, key=lambda p: (-(p.file_size or 0), p.filepath))
    if mode == SORT_SMALLEST:
        return sorted(photos, key=lambda p: (p.file_size or 0, p.filepath))
    trait = _PEOPLE_SORT_TRAIT.get(mode)
    if trait:
        # People photos ranked by the chosen trait; no-face photos (trait 0)
        # fall to the bottom. Quality then filepath break ties.
        return sorted(
            photos,
            key=lambda p: (
                -(getattr(p, trait, 0.0) or 0.0),
                -(p.quality_score or 0.0),
                p.filepath,
            ),
        )
    # SORT_BEST (default): highest quality first.
    return sorted(photos, key=lambda p: (-(p.quality_score or 0), p.filepath))


HOVER_PREVIEW_SIZE = 800   # hover overlay size in points
HOVER_PREVIEW_MAX = 2400   # decode cap in pixels (800 pt at up to 300% scaling)


def cluster_display_label(cluster) -> str:
    """Plain-language label for the cluster list — no developer vocabulary
    like 'Cluster 8 [EXACT] [APPLIED]'. (UX-08)"""
    if cluster.is_exact_dup_group:
        name = "Exact duplicates"
    elif cluster.member_count > 1:
        name = "Similar shots"
    else:
        name = "Single photo"
    text = f"{name} ({cluster.member_count})"
    if cluster.applied:
        text += "  ✓ applied"
    elif cluster.reviewed:
        text += "  ✓ reviewed"
    return text


def _format_size(n: float) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def quality_rating_100(score: float) -> int:
    """Map the [0,1] quality score to an honest 0–100 rating for display.

    The raw score is a bounded [0,1] value now, but shown as '0.47' it
    reads like false precision and means nothing to a user. A 0–100
    rating is the same information without pretending to be exact. The
    within-group 'Best' badge carries the comparison that actually
    matters — this number is only a rough per-photo cue.
    """
    return max(0, min(100, round(score * 100)))


class HoverPreviewWidget(QWidget):
    """Floating preview that shows full-size photo on hover."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        # Frame with shadow
        frame = QFrame()
        frame.setStyleSheet("background: white; border: 2px solid #333;")
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)

        self._image_label = QLabel()
        self._image_label.setAlignment(Qt.AlignCenter)
        frame_layout.addWidget(self._image_label)

        layout.addWidget(frame)

        self.hide()

    def show_preview(self, pixmap: QPixmap, cursor_pos: QPoint):
        """Show preview near cursor position, sharp on scaled displays."""
        screen = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
        ratio = max(1.0, screen.devicePixelRatio())
        target = math.ceil(HOVER_PREVIEW_SIZE * ratio)
        scaled = pixmap.scaled(
            target, target,
            Qt.KeepAspectRatio, Qt.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self._image_label.setPixmap(scaled)
        self.adjustSize()

        # Position near cursor, offset to avoid covering thumbnail
        x = cursor_pos.x() + 20
        y = cursor_pos.y() + 20

        # Keep it on the monitor under the cursor and off the taskbar
        # (was: the primary screen's full geometry).
        area = screen.availableGeometry()
        if x + self.width() > area.right():
            x = cursor_pos.x() - self.width() - 20
        if y + self.height() > area.bottom():
            y = cursor_pos.y() - self.height() - 20
        x = max(area.left(), x)
        y = max(area.top(), y)

        self.move(x, y)
        self.show()
        self.raise_()

    def hide_preview(self):
        """Hide preview."""
        self.hide()


class ThumbnailWidget(QFrame):
    """Single photo thumbnail with verdict indicator and selection."""

    clicked = Signal(str)  # photo_id
    verdict_changed = Signal(str, str)  # photo_id, verdict_value
    hovered = Signal(str, QPoint)  # photo_id, cursor_pos
    open_requested = Signal(str)   # photo_id — double-click: view full size (FEAT-07)
    unhovered = Signal()

    def __init__(self, photo: Photo, parent=None, is_best: bool = False,
                 suggestion: Suggestion | None = None):
        super().__init__(parent)
        self.photo = photo
        self._suggestion = suggestion
        # A star on a photo that is set aside for a better one would contradict it.
        self._is_best = is_best and (suggestion is None or suggestion.verdict == Verdict.KEEP)
        self._selected = False
        self._hover_active = False
        self._display_size = BASE_THUMB_SIZE
        self._source_pixmap = QPixmap()
        self.setFixedSize(BASE_THUMB_SIZE + 16, BASE_THUMB_SIZE + 132)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)  # Enable mouse tracking for hover
        self._build_ui()
        self._update_style()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        # Thumbnail image
        self._image_label = QLabel()
        self._image_label.setFixedSize(self._display_size, self._display_size)
        self._image_label.setAlignment(Qt.AlignCenter)
        self._image_label.setStyleSheet("background-color: palette(alternate-base);")
        self._image_label.setText("Loading...")
        layout.addWidget(self._image_label, alignment=Qt.AlignCenter)

        # Filename
        name = self.photo.filename
        if len(name) > 22:
            name = name[:10] + "..." + name[-9:]
        name_label = QLabel(name)
        name_label.setStyleSheet("font-size: 10px;")
        name_label.setAlignment(Qt.AlignCenter)
        name_label.setToolTip(self.photo.filename)
        layout.addWidget(name_label)

        self._reason_label = QLabel(explain(self.photo, self._suggestion))
        self._reason_label.setStyleSheet("font-size: 10px;")
        self._reason_label.setAlignment(Qt.AlignCenter)
        self._reason_label.setVisible(self._suggestion is not None)
        layout.addWidget(self._reason_label)

        # Quality rating + info row
        info_parts = []
        if self._is_best:
            info_parts.append("★ Best")
        info_parts.append(f"Quality: {quality_rating_100(self.photo.quality_score)}/100")
        if self.photo.dup_type != DupType.NONE:
            info_parts.append(self.photo.dup_type.value.upper())
        if self.photo.face_count > 0:
            face_text = f"{self.photo.face_count} face"
            if self.photo.face_count > 1:
                face_text += "s"
            dist_tag = "close" if self.photo.face_distance == FaceDistance.CLOSE else "far"
            face_text += f" ({dist_tag})"
            info_parts.append(face_text)
        info_label = QLabel(" | ".join(info_parts))
        info_label.setStyleSheet("font-size: 9px; color: #888;")
        info_label.setAlignment(Qt.AlignCenter)
        # Build tooltip with extra metadata
        tooltip_parts = [
            f"File: {self.photo.filename}",
            f"Size: {_format_size(self.photo.file_size)}",
            f"Quality: {quality_rating_100(self.photo.quality_score)}/100"
            + (" (best in group)" if self._is_best else ""),
            f"Sharpness: {self.photo.sharpness:.1f}",
            f"Brightness: {self.photo.brightness:.1f}",
            f"Faces: {self.photo.face_count}",
        ]
        if self.photo.face_count > 0:
            tooltip_parts.append(f"Eyes Open: {self.photo.eyes_open_score * 100:.0f}%")
            tooltip_parts.append(f"Smile: {self.photo.smile_score * 100:.0f}%")
            tooltip_parts.append(f"Isolation: {self.photo.subject_isolation * 100:.0f}%")
            tooltip_parts.append(f"Expression: {self.photo.expression_naturalness * 100:.0f}%")
            tooltip_parts.append(f"Frontal: {self.photo.head_pose_frontal * 100:.0f}%")
        if self.photo.exif_datetime:
            tooltip_parts.append(f"Date: {self.photo.exif_datetime[:19]}")
        info_label.setToolTip("\n".join(tooltip_parts))
        layout.addWidget(info_label)

        # People-photo likability cue (O5): eyes/smile at a glance plus a
        # blink / look-away warning, so the good-vs-bad axis for a shot of
        # people is visible on the card without hovering. Display only — reads
        # already-stored fields, computes nothing.
        if self.photo.face_count > 0:
            eyes_pct = round((self.photo.eyes_open_score or 0.0) * 100)
            smile_pct = round((self.photo.smile_score or 0.0) * 100)
            warn = []
            if (self.photo.eyes_open_score or 0.0) < EXPR_EYES_SHUT_MAX:
                warn.append("blink")
            if (self.photo.head_pose_frontal or 0.0) < EXPR_FRONTAL_MIN:
                warn.append("look-away")
            cue_text = f"eyes {eyes_pct}% · smile {smile_pct}%"
            cue_color = "#8a8a8a"
            if warn:
                cue_text += "  ·  " + " / ".join(warn)
                cue_color = COLOR_DELETE  # this face has a problem worth seeing
            cue_label = QLabel(cue_text)
            cue_label.setStyleSheet(f"font-size: 9px; color: {cue_color};")
            cue_label.setAlignment(Qt.AlignCenter)
            layout.addWidget(cue_label)

        # Keep / Archive / Delete buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(3)

        self._keep_btn = QPushButton("Keep")
        self._keep_btn.setFixedHeight(22)
        self._keep_btn.setStyleSheet(
            f"QPushButton {{ font-size: 9px; padding: 1px 6px; "
            f"background-color: {COLOR_KEEP}; color: white; border-radius: 3px; }}"
            f"QPushButton:hover {{ background-color: #45a049; }}"
        )
        self._keep_btn.setToolTip("Keep (shortcut: K)")
        self._keep_btn.clicked.connect(lambda: self._on_verdict_btn(Verdict.KEEP))
        btn_row.addWidget(self._keep_btn)

        self._archive_btn = QPushButton("Set aside")
        self._archive_btn.setFixedHeight(22)
        self._archive_btn.setStyleSheet(
            f"QPushButton {{ font-size: 9px; padding: 1px 6px; "
            f"background-color: {COLOR_ARCHIVE}; color: white; border-radius: 3px; }}"
            f"QPushButton:hover {{ background-color: #F57C00; }}"
        )
        self._archive_btn.setToolTip("Set aside (shortcut: A)")
        self._archive_btn.clicked.connect(lambda: self._on_verdict_btn(Verdict.ARCHIVE))
        btn_row.addWidget(self._archive_btn)

        self._delete_btn = QPushButton("Delete")
        self._delete_btn.setFixedHeight(22)
        self._delete_btn.setStyleSheet(
            f"QPushButton {{ font-size: 9px; padding: 1px 6px; "
            f"background-color: {COLOR_DELETE}; color: white; border-radius: 3px; }}"
            f"QPushButton:hover {{ background-color: #d32f2f; }}"
        )
        self._delete_btn.setToolTip("Delete to Recycle Bin (shortcut: D)")
        self._delete_btn.clicked.connect(lambda: self._on_verdict_btn(Verdict.DELETE))
        btn_row.addWidget(self._delete_btn)

        # These three are mouse affordances only: keyboard users have K/A/D.
        # Leaving them in the tab chain would put 3 tab stops on EVERY photo
        # (~1500 on a 500-photo batch), making Tab useless for reaching the
        # filters and action bar.
        for btn in (self._keep_btn, self._archive_btn, self._delete_btn):
            btn.setFocusPolicy(Qt.NoFocus)

        layout.addLayout(btn_row)

        # Verdict label
        self._verdict_label = QLabel(self.photo.verdict.value)
        self._verdict_label.setAlignment(Qt.AlignCenter)
        self._verdict_label.setStyleSheet("font-size: 10px; font-weight: bold;")
        layout.addWidget(self._verdict_label)

        # Corner badge — a distinct LETTER per verdict so the state is readable
        # without relying on border colour alone (colour-blind safe). (UX-12)
        self._verdict_badge = QLabel(self)
        self._verdict_badge.setAlignment(Qt.AlignCenter)
        self._verdict_badge.setFixedSize(26, 26)
        self._verdict_badge.move(10, 10)
        self._verdict_badge.raise_()

    def _on_verdict_btn(self, verdict: Verdict):
        self.photo.user_override = True
        self.update_verdict(verdict)
        self.verdict_changed.emit(self.photo.id, verdict.value)

    def set_pixmap(self, pixmap: QPixmap, display_size: int = None):
        """Set pixmap scaled to display_size, adjusting for aspect ratio."""
        if display_size is None:
            display_size = self._display_size
        self._display_size = display_size
        self._source_pixmap = QPixmap(pixmap)
        self._render_pixmap()

    def _render_pixmap(self):
        """Rescale the already-decoded pixmap without touching disk."""
        display_size = self._display_size
        pixmap = self._source_pixmap
        if pixmap.isNull():
            self.setFixedSize(display_size + 16, display_size + 132)
            self._image_label.setFixedSize(display_size, display_size)
            return

        # Scale to SCREEN pixels and tag the pixmap with the display's scale
        # factor, so a 125%/150% screen draws it 1:1 instead of stretching a
        # logical-size image (UX-19).
        ratio = max(1.0, self.devicePixelRatioF())
        target = screen_pixels(self, display_size)
        scaled = pixmap.scaled(
            target, target,
            Qt.KeepAspectRatio, Qt.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)

        # Set the image label to the actual scaled size (not square), in points
        actual_width = math.ceil(scaled.width() / ratio)
        actual_height = math.ceil(scaled.height() / ratio)
        self._image_label.setFixedSize(actual_width, actual_height)
        self._image_label.setPixmap(scaled)
        self._image_label.setText("")

        # Adjust widget height to match actual image height + UI chrome
        # UI chrome = 8px margins + labels + buttons + verdict ≈ 132px
        self.setFixedSize(display_size + 16, actual_height + 132)

    def update_size(self, display_size: int):
        """Resize widget to accommodate new display size."""
        self._display_size = display_size
        self._render_pixmap()

    def set_selected(self, selected: bool):
        # Restyling is the expensive part (several setStyleSheet calls), and the
        # grid calls this on every tile whenever the selection moves — so a tile
        # whose state did not change must not restyle (UX-18).
        if selected == self._selected:
            return
        self._selected = selected
        self._update_style()

    def update_verdict(self, verdict: Verdict):
        self.photo.verdict = verdict
        self._update_style()

    def _style_action_button(self, btn, color: str, active: bool):
        """The active verdict button is filled and ringed; the others are quiet
        outlines — so the row both shows the current decision and lets you
        change it in one click."""
        if active:
            btn.setStyleSheet(
                f"QPushButton {{ font-size: 9px; padding: 2px 6px; "
                f"background-color: {color}; color: white; font-weight: bold; "
                f"border: 2px solid #ffffff; border-radius: 3px; }}"
            )
        else:
            btn.setStyleSheet(
                f"QPushButton {{ font-size: 9px; padding: 2px 6px; "
                f"background-color: transparent; color: {color}; "
                f"border: 1px solid {color}; border-radius: 3px; }}"
                f"QPushButton:hover {{ background-color: {color}; color: white; }}"
            )

    def _update_style(self):
        verdict = self.photo.verdict
        color = VERDICT_COLOR.get(verdict, COLOR_REVIEW)
        tint = VERDICT_TINT.get(verdict, "palette(base)")
        decided = verdict != Verdict.REVIEW

        # Card frame: a thick solid colour when decided; a dashed grey frame
        # while still undecided, so "needs a decision" reads differently from
        # "handled". Selection wins with a bold blue frame — it's the photo the
        # keyboard (K/A/D, arrows) acts on — while the verdict still shows
        # through the card tint and chip.
        if self._selected:
            border = f"4px solid {COLOR_SELECTED}"
        elif decided:
            border = f"5px solid {color}"
        else:
            border = f"3px dashed {COLOR_REVIEW}"
        self.setStyleSheet(
            f"ThumbnailWidget {{ border: {border}; border-radius: 6px; "
            f"background-color: {tint}; }}"
        )

        # Big verdict chip: solid colour when decided (pops), hollow outline
        # when undecided (recedes but flags "you haven't decided").
        self._verdict_label.setText(VERDICT_PILL_TEXT.get(verdict, verdict.value))
        if decided:
            self._verdict_label.setStyleSheet(
                f"QLabel {{ background-color: {color}; color: white; "
                f"font-size: 12px; font-weight: bold; padding: 3px 10px; "
                f"border-radius: 9px; }}"
            )
        else:
            self._verdict_label.setStyleSheet(
                f"QLabel {{ background-color: transparent; color: {COLOR_REVIEW}; "
                f"font-size: 12px; font-weight: bold; padding: 2px 9px; "
                f"border: 2px dashed {COLOR_REVIEW}; border-radius: 9px; }}"
            )

        # Corner letter badge — colour-independent verdict cue (UX-12), enlarged.
        letter = VERDICT_BADGE_LETTER.get(verdict, "?")
        self._verdict_badge.setText(letter)
        self._verdict_badge.setToolTip(VERDICT_LABEL[verdict])
        self._verdict_badge.setStyleSheet(
            f"QLabel {{ background-color: {color}; color: white; "
            f"font-size: 13px; font-weight: bold; border: 2px solid white; "
            f"border-radius: 13px; }}"
        )

        self._reason_label.setText(explain(self.photo, self._suggestion))

        # Action buttons double as a live state display.
        self._style_action_button(self._keep_btn, COLOR_KEEP, verdict == Verdict.KEEP)
        self._style_action_button(self._archive_btn, COLOR_ARCHIVE, verdict == Verdict.ARCHIVE)
        self._style_action_button(self._delete_btn, COLOR_DELETE, verdict == Verdict.DELETE)

    def mousePressEvent(self, event):
        self.clicked.emit(self.photo.id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """View the photo full size inside the app (FEAT-07). The Windows
        viewer is still one key away there (O)."""
        self.open_requested.emit(self.photo.id)
        super().mouseDoubleClickEvent(event)

    def enterEvent(self, event):
        """Mouse entered widget area."""
        # Only show preview if Alt is pressed
        if QApplication.keyboardModifiers() & Qt.AltModifier:
            self._hover_active = True
            cursor_pos = QCursor.pos()
            self.hovered.emit(self.photo.id, cursor_pos)
        super().enterEvent(event)

    def leaveEvent(self, event):
        """Mouse left widget area."""
        if self._hover_active:
            self._hover_active = False
            self.unhovered.emit()
        super().leaveEvent(event)


class ReviewView(QWidget):
    """Main review interface with cluster list and thumbnail grid."""

    apply_requested = Signal()
    delete_now_requested = Signal()  # recycle just the DELETE-marked photos now
    apply_cluster_requested = Signal(str)  # cluster_id
    undo_requested = Signal()
    back_requested = Signal()
    open_log_requested = Signal()
    review_state_changed = Signal()
    previews_requested = Signal(object, int)  # photos, preview step (pixels)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_clusters: list[Cluster] = []
        self._clusters: list[Cluster] = []  # filtered view
        self._cluster_photos: dict[str, list[Photo]] = {}
        self._events: list[Event] = []
        self._event_photos: dict[str, set[str]] = {}  # event_id -> set of photo_ids
        self._thumb_widgets: dict[str, ThumbnailWidget] = {}
        self._current_cluster_idx = -1
        self._selected_photo_id: str | None = None   # anchor / primary
        self._selected_ids: set[str] = set()          # full multi-selection
        self._thumb_memory: OrderedDict[str, QPixmap] = OrderedDict()  # PERF-07 LRU
        # Columns the grid is actually laid out in right now. Up/Down moves by
        # this, not by what *would* fit, so it can never disagree with what
        # the user sees (UX-23).
        self._laid_out_columns = 1
        self._current_photos: list[Photo] = []  # Current cluster photos
        # Which photo ids pass the active filters (None = no filter). Kept so
        # the whole-batch view and batch actions share one filtered set.
        self._passing_photo_ids: set[str] | None = None
        self._flat_total = 0  # total photos in the flat view before render cap
        # Verdict-level undo: shadow of the last-checkpointed (verdict,
        # user_override) per photo, and a stack of prior states to restore.
        self._verdict_shadow: dict[str, tuple] = {}
        self._verdict_undo_stack: list[list[tuple]] = []
        self._current_display_size = BASE_THUMB_SIZE  # Current thumbnail display size
        self._preview_pixmaps: dict[str, QPixmap] = {}
        self._preview_pixmap_size = 0  # preview step the cached previews are at
        self._zoom_debounce = QTimer(self)
        self._zoom_debounce.setSingleShot(True)
        self._zoom_debounce.setInterval(150)
        self._zoom_debounce.timeout.connect(self._apply_zoom_change)
        self._build_ui()
        self._bind_shortcuts()
        # Record every verdict change as an undo step (single, button, bulk).
        self.review_state_changed.connect(self._checkpoint_verdicts)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        # ── Toolbar ──
        toolbar = WrapLayout()

        self._back_btn = QPushButton("← Final check")
        self._back_btn.setToolTip("Back to the summary of what is kept and set aside")
        self._back_btn.clicked.connect(self.back_requested.emit)
        toolbar.addWidget(self._back_btn)

        self._title_label = QLabel("Review")
        self._title_label.setStyleSheet("font-size: 14px; font-weight: bold;")
        toolbar.addWidget(self._title_label)

        self._compare_btn = QPushButton("⇆ Compare")
        self._compare_btn.setToolTip(
            "Compare side by side: the photos you selected (Ctrl+click), "
            f"or this group — up to {MAX_COMPARE} (C)")
        self._compare_btn.clicked.connect(self._open_compare)
        toolbar.addWidget(self._compare_btn)

        self._shortcuts_btn = QPushButton("⌨ Shortcuts")
        self._shortcuts_btn.setToolTip("Show keyboard shortcuts (F1)")
        self._shortcuts_btn.clicked.connect(self._show_shortcuts)
        toolbar.addWidget(self._shortcuts_btn)

        # Export decisions + open the apply log (FEAT-05).
        self._export_btn = QPushButton("Export CSV")
        self._export_btn.setToolTip(
            "Save the full decision list (keep, set aside, delete) as a CSV before "
            "applying.")
        self._export_btn.clicked.connect(self._export_decisions)
        toolbar.addWidget(self._export_btn)

        self._open_log_btn = QPushButton("Open Log")
        self._open_log_btn.setToolTip(
            "Open the folder with PhotoBrain's logs and the last apply record.")
        self._open_log_btn.clicked.connect(self.open_log_requested.emit)
        toolbar.addWidget(self._open_log_btn)

        self._undo_btn = QPushButton("Undo Last Apply")
        self._undo_btn.setEnabled(False)
        self._undo_btn.clicked.connect(self.undo_requested.emit)
        toolbar.addWidget(self._undo_btn)

        # Zoom controls - smooth slider
        zoom_layout = QHBoxLayout()
        zoom_layout.addWidget(QLabel("Zoom:"))

        # Zoom out button
        zoom_out_btn = QPushButton("-")
        zoom_out_btn.setFixedWidth(30)
        zoom_out_btn.setToolTip("Zoom out (smaller thumbnails)")
        zoom_out_btn.clicked.connect(self._zoom_out)
        zoom_layout.addWidget(zoom_out_btn)

        # Smooth zoom slider
        self._zoom_slider = QSlider(Qt.Horizontal)
        self._zoom_slider.setMinimum(MIN_THUMB_SIZE)
        self._zoom_slider.setMaximum(MAX_THUMB_SIZE)
        self._zoom_slider.setValue(BASE_THUMB_SIZE)
        self._zoom_slider.setFixedWidth(150)
        self._zoom_slider.setToolTip(f"Thumbnail size: {BASE_THUMB_SIZE}px")
        self._zoom_slider.valueChanged.connect(self._on_zoom_changed)
        self._zoom_slider.sliderReleased.connect(self._apply_zoom_change_immediately)
        zoom_layout.addWidget(self._zoom_slider)

        # Zoom in button
        zoom_in_btn = QPushButton("+")
        zoom_in_btn.setFixedWidth(30)
        zoom_in_btn.setToolTip("Zoom in (larger thumbnails)")
        zoom_in_btn.clicked.connect(self._zoom_in)
        zoom_layout.addWidget(zoom_in_btn)

        # Reset button
        reset_btn = QPushButton("Reset")
        reset_btn.setFixedWidth(50)
        reset_btn.setToolTip("Reset zoom to default")
        reset_btn.clicked.connect(lambda: self._zoom_slider.setValue(BASE_THUMB_SIZE))
        zoom_layout.addWidget(reset_btn)

        zoom_box = QWidget()
        zoom_layout.setContentsMargins(0, 0, 0, 0)
        zoom_box.setLayout(zoom_layout)
        toolbar.addWidget(zoom_box)

        # Interim delete: recycle only the DELETE-marked photos now, so a big
        # folder can be cleared gradually without applying everything.
        self._delete_now_btn = QPushButton("Delete Marked")
        self._delete_now_btn.setToolTip(
            "Send just the photos marked for deletion to the Recycle Bin now — "
            "an interim step. Your other decisions stay pending.")
        self._delete_now_btn.setStyleSheet(
            "QPushButton { background-color: #F44336; color: white; "
            "font-size: 13px; font-weight: bold; padding: 6px 16px; "
            "border-radius: 4px; }"
            "QPushButton:hover { background-color: #d32f2f; }"
            "QPushButton:disabled { background-color: #e0a5a1; }"
        )
        self._delete_now_btn.setEnabled(False)
        self._delete_now_btn.clicked.connect(self.delete_now_requested.emit)
        toolbar.addWidget(self._delete_now_btn)

        self._apply_btn = QPushButton("Apply Changes")
        self._apply_btn.setToolTip(
            "Move/keep/delete every decided photo. Shows a summary first — "
            "nothing happens until you confirm.")
        self._apply_btn.setStyleSheet(
            "QPushButton { background-color: #4CAF50; color: white; "
            "font-size: 13px; font-weight: bold; padding: 6px 16px; "
            "border-radius: 4px; }"
            "QPushButton:hover { background-color: #45a049; }"
        )
        self._apply_btn.clicked.connect(self.apply_requested.emit)
        toolbar.addWidget(self._apply_btn)

        layout.addLayout(toolbar)

        # ── Filter bar ──
        filter_bar = WrapLayout()

        filter_bar.addWidget(QLabel("Faces:"))
        self._face_filter = QComboBox()
        self._face_filter.addItems([
            FACE_FILTER_ALL, FACE_FILTER_CLOSE, FACE_FILTER_FAR,
            FACE_FILTER_ANY_FACES, FACE_FILTER_NO_FACES, FACE_FILTER_GROUP,
        ])
        self._face_filter.currentTextChanged.connect(self._apply_filters)
        self._face_filter.setMinimumWidth(140)
        filter_bar.addWidget(self._face_filter)


        # Expression filter (O5) — sort/segregate people photos by likability.
        filter_bar.addWidget(QLabel("Expression:"))
        self._expr_filter = QComboBox()
        self._expr_filter.addItems(EXPR_FILTER_OPTIONS)
        self._expr_filter.setToolTip(
            "Isolate people photos by expression: everyone smiling / eyes "
            "open, or quarantine blinks and turn-aways. Only photos with a "
            "detected face match."
        )
        self._expr_filter.currentTextChanged.connect(self._apply_filters)
        self._expr_filter.setMinimumWidth(150)
        filter_bar.addWidget(self._expr_filter)


        filter_bar.addWidget(QLabel("Quality:"))
        self._quality_filter = QComboBox()
        self._quality_filter.addItems([QUALITY_FILTER_ALL, QUALITY_FILTER_LOW])
        self._quality_filter.setToolTip(
            "Low Quality: every photo flagged as junk — blurry, or too dark / "
            "blown-out to use — across all groups. These are left undecided "
            "(not kept, not moved) for you to sweep."
        )
        self._quality_filter.currentTextChanged.connect(self._apply_filters)
        self._quality_filter.setMinimumWidth(150)
        filter_bar.addWidget(self._quality_filter)


        # Duplicate-type filter (O4).
        filter_bar.addWidget(QLabel("Dups:"))
        self._dup_filter = QComboBox()
        self._dup_filter.addItems(DUP_FILTER_OPTIONS)
        self._dup_filter.setToolTip(
            "Show only exact (byte-identical) duplicates, near-duplicates, or "
            "unique photos."
        )
        self._dup_filter.currentTextChanged.connect(self._apply_filters)
        self._dup_filter.setMinimumWidth(140)
        filter_bar.addWidget(self._dup_filter)


        # Hide single auto-keep photos — they need no decision and clutter
        # the list of real duplicate groups. (UX-08)
        self._hide_singletons = QCheckBox("Hide single photos")
        self._hide_singletons.setChecked(True)
        self._hide_singletons.setToolTip(
            "Hide one-photo groups that are already set to Keep — there's "
            "nothing to decide on them. Untick to see every photo.")
        self._hide_singletons.toggled.connect(self._apply_filters)
        filter_bar.addWidget(self._hide_singletons)


        filter_bar.addWidget(QLabel("Event:"))
        self._event_filter = QComboBox()
        self._event_filter.addItem(EVENT_FILTER_ALL)
        self._event_filter.currentTextChanged.connect(self._apply_filters)
        self._event_filter.setMinimumWidth(200)
        filter_bar.addWidget(self._event_filter)


        # Filename search (FEAT-05).
        filter_bar.addWidget(QLabel("Search:"))
        self._search_box = QLineEdit()
        self._search_box.setPlaceholderText("filename…")
        self._search_box.setClearButtonEnabled(True)
        self._search_box.setMaximumWidth(160)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._apply_filters)
        self._search_box.textChanged.connect(self._on_search_text_changed)
        self._search_box.returnPressed.connect(self.flush_search)
        filter_bar.addWidget(self._search_box)


        # Sort within the selected group (FEAT-05).
        filter_bar.addWidget(QLabel("Sort:"))
        self._sort_combo = QComboBox()
        self._sort_combo.addItems(SORT_OPTIONS)
        self._sort_combo.currentTextChanged.connect(self._on_sort_changed)
        filter_bar.addWidget(self._sort_combo)


        # View scope (O1): one group at a time, or the whole batch ranked.
        filter_bar.addWidget(QLabel("View:"))
        self._view_combo = QComboBox()
        self._view_combo.addItems(VIEW_OPTIONS)
        self._view_combo.setToolTip(
            "Groups: review one similar/duplicate group at a time.\n"
            "All photos (ranked): every photo laid out in one quality order "
            "across the whole batch — combine with a filter and the batch "
            "buttons to shortlist or purge in one pass."
        )
        self._view_combo.currentTextChanged.connect(self._on_view_scope_changed)
        self._view_combo.setMinimumWidth(150)
        filter_bar.addWidget(self._view_combo)


        # Overall review progress (FEAT-05).
        self._progress_label = QLabel("")
        self._progress_label.setStyleSheet("font-size: 11px; font-weight: bold;")
        filter_bar.addWidget(self._progress_label)

        # "Preparing thumbnails… N of M" while the background worker runs;
        # empty (zero width) otherwise (PERF-08).
        self._thumb_status = QLabel("")
        self._thumb_status.setStyleSheet("font-size: 11px; color: gray;")
        filter_bar.addWidget(self._thumb_status)


        self._filter_status = QLabel("")
        self._filter_status.setStyleSheet("font-size: 11px; color: #888;")
        filter_bar.addWidget(self._filter_status)

        layout.addLayout(filter_bar)

        # ── Splitter: cluster list | thumbnail grid ──
        splitter = QSplitter(Qt.Horizontal)

        # Left: Cluster list
        self._cluster_list = QListWidget()
        self._cluster_list.setMinimumWidth(200)
        self._cluster_list.setMaximumWidth(280)
        self._cluster_list.currentRowChanged.connect(self._on_cluster_selected)
        splitter.addWidget(self._cluster_list)

        # Right: Thumbnail scroll area
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._grid_container = QWidget()
        self._grid_layout = QGridLayout(self._grid_container)
        # Reflow the grid when the visible area changes width (window resize,
        # maximise, splitter drag) — debounced so a drag reflows once (UX-23).
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.setInterval(120)
        self._reflow_timer.timeout.connect(self._reflow_if_needed)
        self._resize_watcher = _ResizeWatcher(self._reflow_timer.start, self)
        self._grid_layout.setSpacing(8)
        self._grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._scroll.setWidget(self._grid_container)
        self._scroll.viewport().installEventFilter(self._resize_watcher)
        self._wheel_zoom = _CtrlWheelZoom(
            lambda steps: self._zoom_in() if steps > 0 else self._zoom_out(), self)
        self._scroll.viewport().installEventFilter(self._wheel_zoom)

        splitter.addWidget(self._scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        layout.addWidget(splitter, stretch=1)

        # ── Selection bar ── teaches the multi-select gesture when idle, and
        # turns into Keep/Archive/Delete-the-selection controls once 2+ photos
        # are picked (Ctrl/Shift+click). Makes multi-select discoverable and
        # mouse-driven, not keyboard-only.
        sel_bar = WrapLayout()
        self._selection_count_label = QLabel("")
        self._selection_count_label.setStyleSheet("font-size: 12px;")
        sel_bar.addWidget(self._selection_count_label)

        self._btn_select_all = QPushButton("Select All Shown")
        self._btn_select_all.setToolTip(
            "Select every photo currently shown, then Ctrl+click to unpick a "
            "few before acting.")
        self._btn_select_all.clicked.connect(self._select_all_shown)
        sel_bar.addWidget(self._btn_select_all)

        self._btn_keep_sel = QPushButton("Keep Selected")
        self._btn_keep_sel.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_KEEP}; color: white; "
            f"padding: 3px 12px; border-radius: 3px; font-weight: bold; }}")
        self._btn_keep_sel.clicked.connect(self._mark_keep)
        sel_bar.addWidget(self._btn_keep_sel)

        self._btn_archive_sel = QPushButton("Set Selected Aside")
        self._btn_archive_sel.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_ARCHIVE}; color: white; "
            f"padding: 3px 12px; border-radius: 3px; font-weight: bold; }}")
        self._btn_archive_sel.clicked.connect(self._mark_archive)
        sel_bar.addWidget(self._btn_archive_sel)

        self._btn_delete_sel = QPushButton("Delete Selected")
        self._btn_delete_sel.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_DELETE}; color: white; "
            f"padding: 3px 12px; border-radius: 3px; font-weight: bold; }}")
        self._btn_delete_sel.clicked.connect(self._mark_delete)
        sel_bar.addWidget(self._btn_delete_sel)

        self._btn_clear_sel = QPushButton("Clear")
        self._btn_clear_sel.setToolTip("Deselect all")
        self._btn_clear_sel.clicked.connect(self._clear_selection)
        sel_bar.addWidget(self._btn_clear_sel)

        layout.addLayout(sel_bar)
        self._update_selection_bar()  # initial idle state (tip + Select All)

        # ── Action buttons row ──
        actions = WrapLayout()

        self._btn_keep_all = QPushButton("Keep All")
        self._btn_keep_all.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_KEEP}; color: white; "
            f"padding: 4px 12px; border-radius: 3px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #45a049; }}"
        )
        self._btn_keep_all.clicked.connect(self._keep_all)
        actions.addWidget(self._btn_keep_all)

        self._btn_archive_all = QPushButton("Set All Aside")
        self._btn_archive_all.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_ARCHIVE}; color: white; "
            f"padding: 4px 12px; border-radius: 3px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #F57C00; }}"
        )
        self._btn_archive_all.clicked.connect(self._archive_all)
        actions.addWidget(self._btn_archive_all)

        self._btn_delete_all = QPushButton("Delete All")
        self._btn_delete_all.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_DELETE}; color: white; "
            f"padding: 4px 12px; border-radius: 3px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #d32f2f; }}"
        )
        self._btn_delete_all.clicked.connect(self._delete_all)
        actions.addWidget(self._btn_delete_all)


        # Global duplicate resolver (O4) — works in either view scope.
        self._btn_resolve_dups = QPushButton("Resolve Exact Dups")
        self._btn_resolve_dups.setToolTip(
            "Across the whole batch: keep the best copy of every exact "
            "(byte-identical) duplicate group and set the rest aside.")
        self._btn_resolve_dups.clicked.connect(self._resolve_exact_duplicates)
        actions.addWidget(self._btn_resolve_dups)


        # Best-of shortlist + export (O2) — global, work in either view.
        self._btn_best_per_event = QPushButton("Keep Best/Event")
        self._btn_best_per_event.setToolTip(
            "Mark the single best photo from each event as KEEP — a quick "
            "best-of shortlist across the whole batch.")
        self._btn_best_per_event.clicked.connect(self._keep_best_per_event)
        actions.addWidget(self._btn_best_per_event)

        self._btn_export_keepers = QPushButton("Export Keepers…")
        self._btn_export_keepers.setToolTip(
            "Copy every KEEP photo into a folder you choose. Originals stay "
            "exactly where they are.")
        self._btn_export_keepers.clicked.connect(self._export_keepers)
        actions.addWidget(self._btn_export_keepers)


        self._btn_keep_top1 = QPushButton("Keep Top 1")
        self._btn_keep_top1.setToolTip("Keep only the best photo in this cluster")
        self._btn_keep_top1.clicked.connect(lambda: self._keep_top_n(1))
        actions.addWidget(self._btn_keep_top1)

        self._btn_keep_top2 = QPushButton("Keep Top 2")
        self._btn_keep_top2.setToolTip("Keep the top 2 photos in this cluster")
        self._btn_keep_top2.clicked.connect(lambda: self._keep_top_n(2))
        actions.addWidget(self._btn_keep_top2)

        self._btn_delete_rest = QPushButton("Delete Rest")
        self._btn_delete_rest.setToolTip("Mark all non-KEEP photos as DELETE")
        self._btn_delete_rest.clicked.connect(self._delete_rest)
        actions.addWidget(self._btn_delete_rest)

        self._btn_mark_reviewed = QPushButton("Mark Reviewed")
        self._btn_mark_reviewed.clicked.connect(self._mark_reviewed)
        actions.addWidget(self._btn_mark_reviewed)


        self._btn_apply_cluster = QPushButton("Apply Cluster")
        self._btn_apply_cluster.setToolTip("Apply changes for this cluster only (move/delete files)")
        self._btn_apply_cluster.setStyleSheet(
            "QPushButton { background-color: #2196F3; color: white; "
            "padding: 4px 12px; border-radius: 3px; font-weight: bold; }"
            "QPushButton:hover { background-color: #1976D2; }"
        )
        self._btn_apply_cluster.clicked.connect(self._apply_cluster)
        actions.addWidget(self._btn_apply_cluster)

        layout.addLayout(actions)

        # Per-cluster-only actions — disabled in the whole-batch view, where
        # they would be meaningless or dangerous (e.g. "Keep Top 1" across the
        # entire library). The three "…All" buttons stay live in both modes:
        # in the flat view they act on the whole filtered set (with a confirm).
        self._cluster_only_buttons = [
            self._btn_keep_top1, self._btn_keep_top2, self._btn_delete_rest,
            self._btn_mark_reviewed, self._btn_apply_cluster,
        ]
        self._sync_action_labels()

        # ── Status bar ──
        status_row = QHBoxLayout()

        self._cluster_pos_label = QLabel("")
        status_row.addWidget(self._cluster_pos_label)

        status_row.addStretch()

        self._keep_label = QLabel("0 KEEP")
        self._keep_label.setStyleSheet(f"color: {COLOR_KEEP}; font-weight: bold;")
        status_row.addWidget(self._keep_label)

        status_row.addWidget(QLabel("|"))

        self._archive_label = QLabel("0 SET ASIDE")
        self._archive_label.setStyleSheet(f"color: {COLOR_ARCHIVE}; font-weight: bold;")
        status_row.addWidget(self._archive_label)

        status_row.addWidget(QLabel("|"))

        self._delete_label = QLabel("0 DELETE")
        self._delete_label.setStyleSheet(f"color: {COLOR_DELETE}; font-weight: bold;")
        status_row.addWidget(self._delete_label)

        status_row.addWidget(QLabel("|"))

        self._review_label = QLabel("0 REVIEW")
        self._review_label.setStyleSheet(f"color: {COLOR_REVIEW}; font-weight: bold;")
        status_row.addWidget(self._review_label)

        layout.addLayout(status_row)

    def _bind_shortcuts(self):
        # Scope shortcuts to this widget's subtree so they can't fire while
        # the Setup or Scan screen is showing (both live in the same stacked
        # widget). The view grabs focus when shown (showEvent) so the keys
        # work as soon as the review screen appears.
        self.setFocusPolicy(Qt.StrongFocus)

        def sc(keys, target):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(target)

        sc("K", self._mark_keep)
        sc("A", self._mark_archive)
        sc("D", self._mark_delete)
        sc(Qt.Key_Delete, self._mark_delete)  # the obvious key for deleting
        sc("R", self._mark_review)
        sc("J", self._next_cluster)
        sc(Qt.Key_PageDown, self._next_cluster)
        sc(Qt.Key_PageUp, self._prev_cluster)
        # Explicit group navigation that works from anywhere, including while
        # the grid has focus (plain Up/Down there move within the photo grid).
        sc("Ctrl+Down", self._next_cluster)
        sc("Ctrl+Up", self._prev_cluster)
        # Arrows navigate the photo grid itself (UX-12): Left/Right by one,
        # Up/Down by a full row.
        sc(Qt.Key_Right, self._select_next_photo)
        sc(Qt.Key_Left, self._select_prev_photo)
        sc(Qt.Key_Down, self._select_photo_below)
        sc(Qt.Key_Up, self._select_photo_above)
        sc("Ctrl+Return", self.apply_requested.emit)
        sc("Ctrl+Z", self._undo_verdict)
        sc("Ctrl+Shift+Z", self.undo_requested.emit)
        sc("F1", self._show_shortcuts)
        sc("?", self._show_shortcuts)
        sc("C", self._open_compare)
        sc(Qt.Key_Space, self._open_viewer)
        sc(Qt.Key_Return, self._open_viewer)
        sc(Qt.Key_Enter, self._open_viewer)
        # Zoom shortcuts
        sc("+", self._zoom_in)
        sc("=", self._zoom_in)  # Also + without Shift
        sc("-", self._zoom_out)
        sc("0", lambda: self._zoom_slider.setValue(BASE_THUMB_SIZE))  # Reset

        self._install_key_guards()

    def _install_key_guards(self):
        """Give focused controls back the keys they need (see
        _KeyPassthroughGuard). Guards are kept on self so they stay alive."""
        self._key_guards = []

        def guard(widget, keys=_NAV_KEYS, claim_text_keys=False):
            g = _KeyPassthroughGuard(keys, claim_text_keys, parent=self)
            widget.installEventFilter(g)
            self._key_guards.append(g)

        # Group list: Up/Down must move between groups (the natural thing to
        # try). Letters are NOT claimed, so K/A/D still act on the selected
        # photo while browsing groups with the arrows.
        guard(self._cluster_list)

        # Filter/sort dropdowns: arrows change the value and letters
        # type-to-search — neither may trigger a verdict.
        for combo in (
            self._face_filter, self._expr_filter, self._quality_filter,
            self._dup_filter, self._event_filter, self._sort_combo,
            self._view_combo,
        ):
            guard(combo, keys=_NAV_KEYS + _ACTIVATE_KEYS, claim_text_keys=True)

        # Search box (QLineEdit already claims text, arrows move the caret).
        guard(self._search_box,
              keys=(Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End) + _ACTIVATE_KEYS,
              claim_text_keys=True)

        # Zoom slider: arrows nudge the value.
        guard(self._zoom_slider,
              keys=(Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right,
                    Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown))

    def showEvent(self, event):
        super().showEvent(event)
        # Take focus so the widget-scoped shortcuts are active immediately.
        self.setFocus()
        # The grid may have been laid out before the window had its real
        # width. Reflow on the next event-loop turn (once the layout has
        # settled) instead of 120 ms later — otherwise the grid visibly jumps
        # from a few columns to many just after opening (UX-23).
        QTimer.singleShot(0, self._reflow_if_needed)

    # ── Zoom helper methods ──────────────────────────────

    def _get_display_size(self) -> int:
        """Get current thumbnail display size from slider."""
        return self._current_display_size

    def _preview_step_for(self, display_size: int) -> int:
        """Preview step a tile of `display_size` points needs, or 0 when the
        cached thumbnail is already sharp enough on this screen."""
        needed = screen_pixels(self, display_size)
        return 0 if needed <= THUMB_CACHE_SIZE else preview_step(needed)

    def _get_grid_columns(self) -> int:
        """Calculate column count dynamically based on available width and thumb size."""
        # Get available width from scroll area
        available_width = self._scroll.viewport().width()

        # Widget width = display_size + 16px padding
        widget_width = self._current_display_size + 16

        # Add grid spacing (8px between widgets)
        widget_width_with_spacing = widget_width + 8

        # Calculate how many columns fit
        columns = max(1, available_width // widget_width_with_spacing)

        return columns

    def _reflow_if_needed(self):
        """Re-position the existing tiles when a different number of columns
        now fits — no widgets are recreated and no images reloaded (UX-23)."""
        if not self._thumb_widgets:
            return
        cols = self._get_grid_columns()
        if cols == self._laid_out_columns:
            return
        widgets = [self._thumb_widgets[p.id] for p in self._current_photos
                   if p.id in self._thumb_widgets]
        for w in widgets:
            self._grid_layout.removeWidget(w)
        for i, w in enumerate(widgets):
            self._grid_layout.addWidget(w, i // cols, i % cols)
        self._laid_out_columns = cols

    def _show_shortcuts(self):
        ShortcutsHelpDialog(REVIEW_SHORTCUTS, self).exec()

    def _export_decisions(self):
        """Write every photo's current decision to a CSV (FEAT-05)."""
        import csv
        path, _ = QFileDialog.getSaveFileName(
            self, "Export decision list", "photobrain_decisions.csv",
            "CSV files (*.csv)")
        if not path:
            return
        try:
            rows = 0
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(
                    ["group", "filename", "verdict", "quality_rating", "filepath"])
                for cluster in self._all_clusters:
                    label = cluster_display_label(cluster)
                    for p in self._cluster_photos.get(cluster.id, []):
                        writer.writerow([
                            label, p.filename, p.verdict.value,
                            quality_rating_100(p.quality_score), p.filepath,
                        ])
                        rows += 1
            QMessageBox.information(
                self, "Exported",
                f"Wrote {rows} photo decisions to:\n{path}")
        except Exception as error:
            QMessageBox.warning(
                self, "Export failed",
                f"Could not write the CSV file.\n\n{error}")

    def _open_compare(self):
        """Open the selected photos — or the current group — side by side."""
        photos, note = compare_targets(
            self._get_current_photos(), self._selected_ids,
            view_is_one_group=not self._in_global_view())
        if not photos:
            QMessageBox.information(self, "Compare", note)
            return
        CompareDialog(photos, self, note=note, reasons={p.id: self._reason(p) for p in photos}).exec()
        # Reflect any verdicts set in the dialog back into the grid; the
        # emit lets the undo checkpoint record them.
        for p in photos:
            widget = self._thumb_widgets.get(p.id)
            if widget:
                widget.update_verdict(p.verdict)
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _open_viewer(self, photo_id: str = None):
        """Full-size view of the selected (or given) photo, stepping through
        the grid in its displayed order (FEAT-07)."""
        photos = self._get_current_photos()
        if not photos:
            return
        target = photo_id if isinstance(photo_id, str) else self._selected_photo_id
        index = next((i for i, p in enumerate(photos) if p.id == target), 0)
        self._hide_hover_preview()
        viewer = PhotoViewer(photos, index, on_verdict=self._viewer_set_verdict,
                             on_undo=self._viewer_undo, parent=self, reason_for=self._reason)
        viewer.exec()
        # Leave the grid where the user left the viewer.
        last = viewer.current_photo().id
        if last in self._thumb_widgets:
            self._select_photo(last)

    def _reason(self, photo: Photo) -> str:
        return explain(photo, self._suggestions.get(photo.id))

    def _viewer_set_verdict(self, photo: Photo, verdict: Verdict):
        """A decision made in the viewer: same effect, counts and undo step as
        pressing K/A/D on the tile."""
        photo.user_override = True
        widget = self._thumb_widgets.get(photo.id)
        if widget:
            widget.update_verdict(verdict)
        else:
            photo.verdict = verdict
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _viewer_undo(self):
        self._undo_verdict()

    def _zoom_in(self):
        """Increase thumbnail size."""
        current = self._zoom_slider.value()
        # Increase by 20px steps for smooth but noticeable change
        new_value = min(MAX_THUMB_SIZE, current + 20)
        self._zoom_slider.setValue(new_value)

    def _zoom_out(self):
        """Decrease thumbnail size."""
        current = self._zoom_slider.value()
        # Decrease by 20px steps
        new_value = max(MIN_THUMB_SIZE, current - 20)
        self._zoom_slider.setValue(new_value)

    def _on_zoom_changed(self, value: int):
        """Handle zoom slider value change."""
        # Decoded previews stay valid for every zoom level that maps to the
        # same preview step; only a step change makes them stale.
        step = self._preview_step_for(value)
        if step != self._preview_pixmap_size:
            self._preview_pixmaps.clear()
            self._preview_pixmap_size = step
        self._current_display_size = value
        self._zoom_slider.setToolTip(f"Thumbnail size: {value}px")

        # Give immediate feedback using decoded pixmaps already in memory.
        for widget in self._thumb_widgets.values():
            widget.update_size(value)

        # Disk/cache reload and column reflow happen once after dragging pauses.
        self._zoom_debounce.start()

    def _apply_zoom_change(self):
        """Perform the coalesced grid rebuild for the latest slider value."""
        self._rebuild_grid_with_zoom()

        # Re-select current photo if any
        if self._selected_photo_id:
            widget = self._thumb_widgets.get(self._selected_photo_id)
            if widget:
                widget.set_selected(True)

    def _apply_zoom_change_immediately(self):
        """Commit the final slider position when the handle is released."""
        self._zoom_debounce.stop()
        self._apply_zoom_change()

    def _rebuild_grid_with_zoom(self):
        """Rebuild thumbnail grid with current zoom level."""
        # Clear existing grid: detach from the tree immediately (setParent)
        # AND schedule deletion (deleteLater), so old widgets neither linger
        # in the layout nor leak as parentless orphans.
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()

        self._thumb_widgets.clear()

        if not self._current_photos:
            return

        display_size = self._get_display_size()
        step = self._preview_step_for(display_size)
        if step != self._preview_pixmap_size:
            self._preview_pixmaps.clear()
            self._preview_pixmap_size = step
        grid_columns = self._get_grid_columns()
        missing_previews: list[Photo] = []

        # "Best in group" cue: the top-scored photo, only when there is a
        # genuine choice (more than one photo in the cluster).
        best_photo_id = None
        if len(self._current_photos) > 1:
            # Same ordering the verdict ranking uses: highest score, then
            # smallest filepath — so 'Best' marks the photo kept first.
            best_photo_id = min(
                self._current_photos,
                key=lambda p: (-p.quality_score, p.filepath),
            ).id

        for i, photo in enumerate(self._current_photos):
            widget = ThumbnailWidget(photo, is_best=(photo.id == best_photo_id),
                                     suggestion=self._suggestions.get(photo.id))
            widget.update_size(display_size)

            # Load high-res or cached thumbnail
            if step:
                pixmap = self._preview_pixmaps.get(photo.id, QPixmap())
                if pixmap.isNull():
                    if photo.thumb_path and os.path.isfile(photo.thumb_path):
                        pixmap = self._thumb_pixmap(photo.thumb_path)
                    missing_previews.append(photo)
            else:
                # Use cached 200×200 for smaller sizes
                if photo.thumb_path and os.path.isfile(photo.thumb_path):
                    pixmap = self._thumb_pixmap(photo.thumb_path)
                else:
                    pixmap = QPixmap()

            widget.set_pixmap(pixmap, display_size)

            # Connect signals
            widget.clicked.connect(self._on_photo_clicked)
            widget.verdict_changed.connect(self._on_thumb_verdict_changed)
            widget.hovered.connect(self._show_hover_preview)
            widget.open_requested.connect(self._open_viewer)
            widget.unhovered.connect(self._hide_hover_preview)

            # Add to grid
            row = i // grid_columns
            col = i % grid_columns
            self._grid_layout.addWidget(widget, row, col)

            self._thumb_widgets[photo.id] = widget
        self._laid_out_columns = grid_columns

        if missing_previews:
            self.previews_requested.emit(missing_previews, step)

    @Slot(str, int, object)
    def on_preview_ready(self, photo_id: str, step: int, image):
        """Swap in a worker-decoded preview if it still matches the view."""
        if step != self._preview_step_for(self._current_display_size):
            return
        if not any(photo.id == photo_id for photo in self._current_photos):
            return
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            return
        self._preview_pixmaps[photo_id] = pixmap
        self._preview_pixmap_size = step
        widget = self._thumb_widgets.get(photo_id)
        if widget:
            widget.set_pixmap(pixmap, self._current_display_size)

    def _show_hover_preview(self, photo_id: str, cursor_pos: QPoint):
        """Show full-size preview on hover."""
        photo = next((p for p in self._current_photos if p.id == photo_id), None)
        if not photo:
            return

        # Decode downscaled to the overlay size — loading a full 12–48MP
        # original mid-mouse-move would freeze the grid.
        needed = min(HOVER_PREVIEW_MAX, screen_pixels(self, HOVER_PREVIEW_SIZE))
        pixmap = load_bounded_pixmap(photo.filepath, needed)
        if pixmap.isNull():
            return

        if not hasattr(self, '_hover_preview'):
            self._hover_preview = HoverPreviewWidget(self)

        self._hover_preview.show_preview(pixmap, cursor_pos)

    def _hide_hover_preview(self):
        """Hide hover preview."""
        if hasattr(self, '_hover_preview'):
            self._hover_preview.hide_preview()

    # ── Data loading ─────────────────────────────────────

    def load_data(
        self,
        clusters: list[Cluster],
        cluster_photos: dict[str, list[Photo]],
        has_undo: bool = False,
        events: list[Event] | None = None,
        suggestions: dict[str, Suggestion] | None = None,
    ):
        self._suggestions = suggestions or {}
        self._all_clusters = clusters
        self._cluster_photos = cluster_photos
        self._preview_pixmaps.clear()
        self._undo_btn.setEnabled(has_undo)
        # Fresh data => start the verdict-undo history from this state.
        self._reset_verdict_history()

        # Build event data
        self._events = events or []
        self._event_photos.clear()
        for photos in cluster_photos.values():
            for p in photos:
                if p.event_id:
                    if p.event_id not in self._event_photos:
                        self._event_photos[p.event_id] = set()
                    self._event_photos[p.event_id].add(p.id)

        # Populate event filter
        self._event_filter.blockSignals(True)
        self._event_filter.clear()
        self._event_filter.addItem(EVENT_FILTER_ALL)
        for event in self._events:
            count_text = f" ({event.photo_count})" if event.photo_count else ""
            self._event_filter.addItem(f"{event.label}{count_text}", event.id)
        self._event_filter.blockSignals(False)

        # Reset face filter
        self._face_filter.blockSignals(True)
        self._face_filter.setCurrentIndex(0)
        self._face_filter.blockSignals(False)

        # Reset quality filter
        self._quality_filter.blockSignals(True)
        self._quality_filter.setCurrentIndex(0)
        self._quality_filter.blockSignals(False)

        # Reset expression filter
        self._expr_filter.blockSignals(True)
        self._expr_filter.setCurrentIndex(0)
        self._expr_filter.blockSignals(False)

        # Reset duplicate filter
        self._dup_filter.blockSignals(True)
        self._dup_filter.setCurrentIndex(0)
        self._dup_filter.blockSignals(False)

        self._apply_filters()

    @Slot(str, str)
    def shown_photos(self) -> list[Photo]:
        """The photos currently laid out in the grid, in display order."""
        return list(self._current_photos)

    def set_thumb_progress(self, done: int, total: int):
        self._thumb_status.setText(
            "" if done >= total else f"  Preparing thumbnails… {done:,} of {total:,}")

    def _on_search_text_changed(self, text: str):
        if text:
            self._search_timer.start()      # restart: filter once typing pauses
        else:
            self.flush_search()             # cleared: show everything at once

    def flush_search(self):
        """Apply a pending search now (Enter, clear button, tests)."""
        self._search_timer.stop()
        self._apply_filters()

    def _thumb_pixmap(self, path: str) -> QPixmap:
        """Decoded thumbnail from the in-memory LRU, reading disk only once."""
        cache = self._thumb_memory
        pixmap = cache.get(path)
        if pixmap is not None:
            cache.move_to_end(path)
            return pixmap
        pixmap = QPixmap(path)
        if not pixmap.isNull():
            cache[path] = pixmap
            if len(cache) > THUMB_MEMORY_CACHE:
                cache.popitem(last=False)
        return pixmap

    def on_thumb_ready(self, photo_id: str, thumb_path: str):
        widget = self._thumb_widgets.get(photo_id)
        if not widget or not os.path.isfile(thumb_path):
            return
        # Don't let a late 200px thumbnail overwrite a high-res preview the
        # user already zoomed into.
        if screen_pixels(widget, widget._display_size) > THUMB_CACHE_SIZE:
            return
        pixmap = self._thumb_pixmap(thumb_path)
        if not pixmap.isNull():
            widget.set_pixmap(pixmap)

    # ── Filtering ────────────────────────────────────────

    def _low_quality_photo_ids(self) -> set[str]:
        """Every photo flagged as low quality, across all groups — so the
        'Low Quality' filter gathers the whole junk pile (standalone shots
        AND members of all-junk similar/duplicate groups) for a quick sweep."""
        ids: set[str] = set()
        for members in self._cluster_photos.values():
            for p in members:
                if is_low_quality(p):
                    ids.add(p.id)
        return ids

    def current_zoom(self) -> int:
        """Current thumbnail zoom (for persistence, UX-13)."""
        return self._zoom_slider.value()

    def set_zoom(self, value: int) -> None:
        self._zoom_slider.setValue(int(value))

    def set_hide_singletons(self, on: bool) -> None:
        self._hide_singletons.setChecked(bool(on))

    def hide_singletons_enabled(self) -> bool:
        return self._hide_singletons.isChecked()

    def get_view_state(self) -> dict:
        """Snapshot the filters and selected group so a reload (e.g. after
        Apply) can put the user back where they were (UX-10)."""
        current_id = None
        if 0 <= self._current_cluster_idx < len(self._clusters):
            current_id = self._clusters[self._current_cluster_idx].id
        return {
            "face": self._face_filter.currentText(),
            "quality": self._quality_filter.currentText(),
            "expr": self._expr_filter.currentText(),
            "dup": self._dup_filter.currentText(),
            "view": self._view_combo.currentText(),
            "event_idx": self._event_filter.currentIndex(),
            "hide_singletons": self._hide_singletons.isChecked(),
            "search": self._search_box.text(),
            "sort": self._sort_combo.currentText(),
            "cluster_id": current_id,
        }

    def apply_view_state(self, state: dict):
        """Restore a snapshot from get_view_state()."""
        if not state:
            return
        for widget, setter, value in (
            (self._face_filter, self._face_filter.setCurrentText, state.get("face")),
            (self._quality_filter, self._quality_filter.setCurrentText, state.get("quality")),
            (self._expr_filter, self._expr_filter.setCurrentText, state.get("expr")),
            (self._dup_filter, self._dup_filter.setCurrentText, state.get("dup")),
            (self._view_combo, self._view_combo.setCurrentText, state.get("view")),
            (self._hide_singletons, self._hide_singletons.setChecked, state.get("hide_singletons")),
        ):
            widget.blockSignals(True)
            if value is not None:
                setter(value)
            widget.blockSignals(False)
        self._sync_action_labels()
        self._event_filter.blockSignals(True)
        idx = state.get("event_idx", 0)
        if idx is not None and 0 <= idx < self._event_filter.count():
            self._event_filter.setCurrentIndex(idx)
        self._event_filter.blockSignals(False)

        self._search_box.blockSignals(True)
        self._search_box.setText(state.get("search", "") or "")
        self._search_box.blockSignals(False)
        self._sort_combo.blockSignals(True)
        sort_val = state.get("sort")
        if sort_val:
            self._sort_combo.setCurrentText(sort_val)
        self._sort_combo.blockSignals(False)

        self._apply_filters()

        cid = state.get("cluster_id")
        if cid is not None:
            for row, c in enumerate(self._clusters):
                if c.id == cid:
                    self._cluster_list.setCurrentRow(row)
                    break

    def _is_hideable_singleton(self, cluster) -> bool:
        """A one-photo group whose only photo is set to Keep — there's
        nothing to decide, so it's safe to hide from the review list."""
        if cluster.member_count != 1:
            return False
        members = self._cluster_photos.get(cluster.id, [])
        return len(members) == 1 and members[0].verdict == Verdict.KEEP

    def _apply_filters(self):
        face_filter = self._face_filter.currentText()
        quality_filter = self._quality_filter.currentText()
        event_idx = self._event_filter.currentIndex()
        event_id = self._event_filter.currentData() if event_idx > 0 else None

        # Determine which photo IDs pass the filters
        passing_photo_ids: set[str] | None = None

        # Event filter
        if event_id:
            passing_photo_ids = self._event_photos.get(event_id, set()).copy()

        # Quality filter (every low-quality photo, across all groups)
        if quality_filter == QUALITY_FILTER_LOW:
            low_ids = self._low_quality_photo_ids()
            passing_photo_ids = (
                low_ids if passing_photo_ids is None
                else passing_photo_ids & low_ids
            )

        # Face filter
        if face_filter != FACE_FILTER_ALL:
            face_ids: set[str] = set()
            for photos in self._cluster_photos.values():
                for p in photos:
                    if face_filter == FACE_FILTER_CLOSE and p.face_distance == FaceDistance.CLOSE:
                        face_ids.add(p.id)
                    elif face_filter == FACE_FILTER_FAR and p.face_distance == FaceDistance.FAR:
                        face_ids.add(p.id)
                    elif face_filter == FACE_FILTER_ANY_FACES and p.face_count > 0:
                        face_ids.add(p.id)
                    elif face_filter == FACE_FILTER_NO_FACES and p.face_count == 0:
                        face_ids.add(p.id)
                    elif face_filter == FACE_FILTER_GROUP and p.face_count >= 3:
                        face_ids.add(p.id)

            if passing_photo_ids is not None:
                passing_photo_ids &= face_ids
            else:
                passing_photo_ids = face_ids

        # Duplicate-type filter (O4).
        dup_filter = self._dup_filter.currentText()
        if dup_filter != DUP_FILTER_ALL:
            dup_ids = {
                p.id for photos in self._cluster_photos.values() for p in photos
                if photo_matches_dup(p, dup_filter)
            }
            passing_photo_ids = (
                dup_ids if passing_photo_ids is None
                else passing_photo_ids & dup_ids
            )

        # Expression filter (O5): people photos by likability.
        expr_filter = self._expr_filter.currentText()
        if expr_filter != EXPR_FILTER_ALL:
            expr_ids = {
                p.id for photos in self._cluster_photos.values() for p in photos
                if photo_matches_expression(p, expr_filter)
            }
            passing_photo_ids = (
                expr_ids if passing_photo_ids is None
                else passing_photo_ids & expr_ids
            )

        # Filename search (FEAT-05).
        query = self._search_box.text().strip().lower()
        if query:
            search_ids = {
                p.id for photos in self._cluster_photos.values() for p in photos
                if query in p.filename.lower()
            }
            passing_photo_ids = (
                search_ids if passing_photo_ids is None
                else passing_photo_ids & search_ids
            )

        # Remember the filtered photo set so the whole-batch view and the
        # cross-cluster batch actions operate on exactly what's showing.
        self._passing_photo_ids = passing_photo_ids

        # Filter clusters: show clusters that have at least one passing photo
        if passing_photo_ids is not None:
            self._clusters = []
            for c in self._all_clusters:
                members = self._cluster_photos.get(c.id, [])
                if any(p.id in passing_photo_ids for p in members):
                    self._clusters.append(c)
        else:
            self._clusters = list(self._all_clusters)

        # Hide single auto-keep photos (nothing to decide) unless asked to show
        # them. (UX-08)
        hidden_singletons = 0
        if self._hide_singletons.isChecked():
            kept = [c for c in self._clusters if not self._is_hideable_singleton(c)]
            hidden_singletons = len(self._clusters) - len(kept)
            self._clusters = kept

        # Update filter status
        total_photos = sum(len(self._cluster_photos.get(c.id, [])) for c in self._all_clusters)
        hidden_note = (
            f" · {hidden_singletons} single photo(s) hidden"
            if hidden_singletons else ""
        )
        if passing_photo_ids is not None:
            matching_photos = len(passing_photo_ids)
            self._filter_status.setText(
                f"Showing {len(self._clusters)} of {len(self._all_clusters)} groups "
                f"({matching_photos} of {total_photos} photos){hidden_note}"
            )
        else:
            self._filter_status.setText(
                f"{len(self._clusters)} groups, {total_photos} photos{hidden_note}"
            )

        # Rebuild cluster list
        self._cluster_list.blockSignals(True)
        self._cluster_list.clear()
        for c in self._clusters:
            self._cluster_list.addItem(QListWidgetItem(cluster_display_label(c)))
        self._cluster_list.blockSignals(False)

        self._update_global_counts()

        if self._in_global_view():
            # Whole batch in one ranked grid; the cluster list is inert here.
            self._cluster_list.setCurrentRow(-1)
            self._show_all_photos_ranked()
        elif self._clusters:
            self._cluster_list.setCurrentRow(0)
        else:
            # Clear grid
            self._clear_grid()
            self._cluster_pos_label.setText(self._empty_state_message())

    def _empty_state_message(self) -> str:
        """Explain *why* the grid is empty in plain language (UX-10)."""
        if not self._all_clusters:
            return ("Your library is already clean — no duplicates or "
                    "groups to review.")
        filters_active = (
            self._face_filter.currentText() != FACE_FILTER_ALL
            or self._quality_filter.currentText() != QUALITY_FILTER_ALL
            or self._expr_filter.currentText() != EXPR_FILTER_ALL
            or self._dup_filter.currentText() != DUP_FILTER_ALL
            or self._event_filter.currentIndex() > 0
        )
        if filters_active:
            return "No groups match the current filters — adjust the filters above."
        # No filters active: everything left was a hidden single auto-keep.
        return ("Your library is already clean — every photo is a keeper "
                "with no duplicates. Untick “Hide single photos” to see them.")

    def _clear_grid(self):
        self._thumb_widgets.clear()
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    # ── Cluster selection ────────────────────────────────

    @Slot(int)
    def _on_cluster_selected(self, row: int):
        if self._in_global_view():
            return  # cluster list is inert in the whole-batch view
        if row < 0 or row >= len(self._clusters):
            return
        self._current_cluster_idx = row
        cluster = self._clusters[row]
        photos = self._cluster_photos.get(cluster.id, [])
        self._show_cluster_photos(cluster, photos)
        self._cluster_pos_label.setText(
            f"Cluster {row + 1} of {len(self._clusters)} "
            f"({cluster.member_count} photos)"
        )

    def _show_cluster_photos(self, cluster: Cluster, photos: list[Photo]):
        ordered = sort_photos(photos, self._sort_combo.currentText())
        if ordered is not self._current_photos:
            self._preview_pixmaps.clear()
        self._current_photos = ordered
        self._rebuild_grid_with_zoom()

        if ordered:
            self._select_photo(ordered[0].id)

    def _on_sort_changed(self):
        """Re-render the current view in the newly chosen order (FEAT-05)."""
        if self._in_global_view():
            self._show_all_photos_ranked()
        elif 0 <= self._current_cluster_idx < len(self._clusters):
            cluster = self._clusters[self._current_cluster_idx]
            photos = self._cluster_photos.get(cluster.id, [])
            self._show_cluster_photos(cluster, photos)

    # ── Whole-batch ("All photos, ranked") view (O1) ─────

    def _in_global_view(self) -> bool:
        return self._view_combo.currentText() == VIEW_ALL

    def _filtered_photos(self) -> list[Photo]:
        """Every photo that passes the active filters, across all clusters.
        This is the true batch-action target — not the (possibly capped) set
        rendered in the grid."""
        photos = self._all_photos()
        if self._passing_photo_ids is not None:
            photos = [p for p in photos if p.id in self._passing_photo_ids]
        return photos

    def _show_all_photos_ranked(self):
        """Lay every filtered photo out in one quality order (O1)."""
        ordered = sort_photos(self._filtered_photos(),
                              self._sort_combo.currentText())
        self._flat_total = len(ordered)
        if len(ordered) > MAX_FLAT_GRID:
            ordered = ordered[:MAX_FLAT_GRID]
        self._preview_pixmaps.clear()
        self._current_photos = ordered
        self._current_cluster_idx = -1
        self._rebuild_grid_with_zoom()
        if ordered:
            self._select_photo(ordered[0].id)
        shown = len(ordered)
        if not self._flat_total:
            self._cluster_pos_label.setText(self._empty_state_message())
        elif self._flat_total > shown:
            self._cluster_pos_label.setText(
                f"All photos (ranked) — showing top {shown} of "
                f"{self._flat_total}; narrow with filters to reach the rest"
            )
        else:
            self._cluster_pos_label.setText(
                f"All {self._flat_total} photos (ranked)"
            )

    def _on_view_scope_changed(self):
        self._sync_action_labels()
        self._apply_filters()

    def _sync_action_labels(self):
        """Adapt the action row to the current view scope: the three '…All'
        buttons act on the whole filtered set in the flat view; the
        per-cluster-only buttons are disabled there."""
        glob = self._in_global_view()
        self._cluster_list.setEnabled(not glob)
        for b in self._cluster_only_buttons:
            b.setEnabled(not glob)
        if glob:
            self._btn_keep_all.setText("Keep All Shown")
            self._btn_archive_all.setText("Set All Shown Aside")
            self._btn_delete_all.setText("Delete All Shown")
            self._btn_keep_all.setToolTip(
                "Mark every photo matching the current filters as KEEP")
            self._btn_archive_all.setToolTip(
                "Move every photo matching the current filters to the set-aside folder "
                "(reversible)")
            self._btn_delete_all.setToolTip(
                "Send every photo matching the current filters to the "
                "Recycle Bin")
        else:
            self._btn_keep_all.setText("Keep All")
            self._btn_archive_all.setText("Set All Aside")
            self._btn_delete_all.setText("Delete All")
            self._btn_keep_all.setToolTip("Mark all photos in this cluster as KEEP")
            self._btn_archive_all.setToolTip(
                "Move all photos in this group to the set-aside folder (safe, reversible)")
            self._btn_delete_all.setToolTip(
                "Permanently delete all photos in this cluster (Recycle Bin)")

    # ── Photo selection ──────────────────────────────────

    @Slot(str)
    def _on_photo_clicked(self, photo_id: str):
        # Ctrl+click toggles one; Shift+click extends a range; plain click
        # selects just one (FEAT-03).
        mods = QApplication.keyboardModifiers()
        if mods & Qt.ControlModifier:
            self._toggle_selection(photo_id)
        elif mods & Qt.ShiftModifier and self._selected_photo_id:
            self._range_selection(photo_id)
        else:
            self._select_photo(photo_id)
        # Reclaim keyboard focus for the grid: after the user has touched a
        # filter/sort dropdown or the cluster list, focus is stuck there and
        # the arrow keys / K,A,D shortcuts would drive that control instead of
        # the photos. Clicking a photo puts the keyboard back on the grid.
        self.setFocus()

    def _select_photo(self, photo_id: str):
        """Single-select: replaces the whole selection with one photo."""
        self._selected_photo_id = photo_id
        self._selected_ids = {photo_id} if photo_id in self._thumb_widgets else set()
        self._apply_selection_visuals()
        self._ensure_selected_visible()

    def _ensure_selected_visible(self):
        """Scroll the grid so the selected photo is on screen — otherwise
        arrow-key navigation moves an unseen selection and looks broken."""
        widget = self._thumb_widgets.get(self._selected_photo_id)
        if widget:
            self._scroll.ensureWidgetVisible(widget, 0, 40)

    def _toggle_selection(self, photo_id: str):
        if photo_id in self._selected_ids:
            self._selected_ids.discard(photo_id)
            if self._selected_photo_id == photo_id:
                self._selected_photo_id = next(iter(self._selected_ids), None)
        else:
            self._selected_ids.add(photo_id)
            self._selected_photo_id = photo_id
        self._apply_selection_visuals()

    def _range_selection(self, photo_id: str):
        ids = [p.id for p in self._get_current_photos()]
        if self._selected_photo_id not in ids or photo_id not in ids:
            self._select_photo(photo_id)
            return
        lo, hi = sorted((ids.index(self._selected_photo_id), ids.index(photo_id)))
        self._selected_ids.update(ids[lo:hi + 1])
        self._apply_selection_visuals()

    def _apply_selection_visuals(self):
        for pid, widget in self._thumb_widgets.items():
            widget.set_selected(pid in self._selected_ids)
        self._update_selection_bar()

    def _update_selection_bar(self):
        """When 2+ photos are picked, show Keep/Archive/Delete-selection
        controls; otherwise teach the gesture."""
        n = len(self._selected_ids)
        multi = n >= 2
        for b in (self._btn_keep_sel, self._btn_archive_sel,
                  self._btn_delete_sel, self._btn_clear_sel):
            b.setVisible(multi)
        self._btn_select_all.setVisible(not multi)
        if multi:
            self._selection_count_label.setText(f"{n} photos selected —")
            self._selection_count_label.setStyleSheet(
                f"font-size: 12px; font-weight: bold; color: {COLOR_SELECTED};")
        else:
            self._selection_count_label.setText(
                "Ctrl+click selects several photos to decide together. Press ? for all shortcuts.")
            self._selection_count_label.setStyleSheet(
                "font-size: 12px; color: #888;")

    def _clear_selection(self):
        self._selected_ids = set()
        self._selected_photo_id = None
        self._apply_selection_visuals()

    def _select_all_shown(self):
        """Select every photo currently rendered in the grid."""
        self._selected_ids = {
            p.id for p in self._current_photos if p.id in self._thumb_widgets
        }
        self._selected_photo_id = next(iter(self._selected_ids), None)
        self._apply_selection_visuals()

    def _get_current_photos(self) -> list[Photo]:
        # The displayed (sorted) order, so keyboard navigation matches the grid.
        return self._current_photos

    def _selected_photo_index(self) -> int:
        photos = self._get_current_photos()
        for i, p in enumerate(photos):
            if p.id == self._selected_photo_id:
                return i
        return -1

    # ── Verdict-level undo (Ctrl+Z) ──────────────────────

    def _all_photos(self) -> list[Photo]:
        photos = []
        for group in self._cluster_photos.values():
            photos.extend(group)
        return photos

    def _reset_verdict_history(self):
        self._verdict_shadow = {
            p.id: (p.verdict, p.user_override) for p in self._all_photos()
        }
        self._verdict_undo_stack.clear()

    def _checkpoint_verdicts(self):
        """Record any verdict changes since the last checkpoint as one undo
        step. Captures single, button and bulk changes uniformly by diffing
        current photo state against the shadow."""
        changed = []
        for p in self._all_photos():
            old = self._verdict_shadow.get(p.id)
            cur = (p.verdict, p.user_override)
            if old is None:
                self._verdict_shadow[p.id] = cur
            elif old != cur:
                changed.append((p.id, old[0], old[1]))
                self._verdict_shadow[p.id] = cur
        if changed:
            self._verdict_undo_stack.append(changed)

    def _undo_verdict(self):
        """Undo the most recent verdict change(s) — the user's last decision."""
        if not self._verdict_undo_stack:
            return
        entry = self._verdict_undo_stack.pop()
        by_id = {p.id: p for p in self._all_photos()}
        for photo_id, verdict, override in entry:
            p = by_id.get(photo_id)
            if p is None:
                continue
            p.verdict = verdict
            p.user_override = override
            self._verdict_shadow[photo_id] = (verdict, override)
            widget = self._thumb_widgets.get(photo_id)
            if widget:
                widget.update_verdict(verdict)
        self._update_global_counts()
        self._update_cluster_list_item()
        # Persist the reverted state; shadow already matches, so this emit
        # will not record a new undo step.
        self.review_state_changed.emit()

    # ── Verdict actions ──────────────────────────────────

    @Slot(str, str)
    def _on_thumb_verdict_changed(self, photo_id: str, verdict_value: str):
        """Handle a verdict change from an on-card button. If the clicked photo
        is part of a multi-selection, apply the same verdict to the whole
        selection, so the on-card buttons respect multi-select too."""
        verdict = Verdict(verdict_value)
        if photo_id in self._selected_ids and len(self._selected_ids) > 1:
            for pid in self._selected_ids:
                widget = self._thumb_widgets.get(pid)
                if widget:
                    widget.photo.user_override = True
                    widget.update_verdict(verdict)
        else:
            for photo in self._current_photos:
                if photo.id == photo_id:
                    photo.user_override = True
                    break
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _set_selected_verdict(self, verdict: Verdict):
        # Apply to every selected photo (FEAT-03), or the anchor as a fallback.
        target_ids = self._selected_ids or (
            {self._selected_photo_id} if self._selected_photo_id else set())
        applied = False
        for pid in target_ids:
            widget = self._thumb_widgets.get(pid)
            if widget:
                widget.photo.user_override = True
                widget.update_verdict(verdict)
                applied = True
        if applied:
            self._update_global_counts()
            self._update_cluster_list_item()
            self.review_state_changed.emit()

    def _mark_keep(self):
        self._set_selected_verdict(Verdict.KEEP)

    def _mark_archive(self):
        self._set_selected_verdict(Verdict.ARCHIVE)

    def _mark_delete(self):
        self._set_selected_verdict(Verdict.DELETE)

    def _mark_review(self):
        self._set_selected_verdict(Verdict.REVIEW)

    def _keep_all(self):
        """Mark all photos in the current cluster as KEEP."""
        self._set_all_verdict(Verdict.KEEP)

    def _archive_all(self):
        """Mark all photos in the current cluster as ARCHIVE."""
        self._set_all_verdict(Verdict.ARCHIVE)

    def _delete_all(self):
        """Mark all photos in the current cluster as DELETE."""
        self._set_all_verdict(Verdict.DELETE)

    def _set_all_verdict(self, verdict: Verdict):
        """Apply a verdict to the whole current target set — the selected
        cluster in Groups view, or every filtered photo in the whole-batch
        view (the fast reversible purge / shortlist, O2/O3)."""
        photos = self._target_photos_for_bulk()
        action = {
            Verdict.KEEP: "Keep", Verdict.ARCHIVE: "Set aside",
            Verdict.DELETE: "Delete", Verdict.REVIEW: "Flag",
        }.get(verdict, "Update")
        if not self._confirm_bulk(action, verdict, len(photos)):
            return
        self._apply_bulk_verdict(photos, verdict)

    def _target_photos_for_bulk(self) -> list[Photo]:
        if self._in_global_view():
            return self._filtered_photos()
        return self._get_current_photos()

    def _apply_bulk_verdict(self, photos: list[Photo], verdict: Verdict):
        """Pure mutation (no dialog) — set the verdict on every photo, refresh
        any on-screen widgets, and record one undo step."""
        for p in photos:
            p.verdict = verdict
            p.user_override = True
            widget = self._thumb_widgets.get(p.id)
            if widget:
                widget.update_verdict(verdict)
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _confirm_bulk(self, action_word: str, verdict: Verdict, count: int) -> bool:
        """Confirm a bulk verdict when it's consequential — any DELETE, any
        whole-batch action, or more than 25 photos. Small per-cluster
        Keep/Archive stay one-click."""
        if count <= 0:
            return False
        noisy = (
            self._in_global_view()
            or verdict == Verdict.DELETE
            or count > 25
        )
        if not noisy:
            return True
        if verdict == Verdict.DELETE:
            tail = ("\n\nThey go to the Recycle Bin — recoverable from "
                    "Windows, but the app won't undo it.")
        elif verdict == Verdict.ARCHIVE:
            tail = "\n\nThey move to a separate folder when you sort (reversible)."
        else:
            tail = ""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(f"{action_word} {count} photo(s)?")
        box.setText(
            f"{action_word} {count} photo(s)?{tail}\n\n"
            "Nothing moves until you click Apply Changes."
        )
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def _keep_top_n(self, n: int):
        photos = self._get_current_photos()
        ranked = sorted(photos, key=lambda p: (-p.quality_score, p.filepath))
        for i, p in enumerate(ranked):
            verdict = Verdict.KEEP if i < n else Verdict.DELETE
            p.verdict = verdict
            p.user_override = True
            widget = self._thumb_widgets.get(p.id)
            if widget:
                widget.update_verdict(verdict)
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _delete_rest(self):
        photos = self._get_current_photos()
        for p in photos:
            if p.verdict != Verdict.KEEP:
                p.verdict = Verdict.DELETE
                p.user_override = True
                widget = self._thumb_widgets.get(p.id)
                if widget:
                    widget.update_verdict(Verdict.DELETE)
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    # ── Duplicate resolution (O4) ────────────────────────

    def _plan_exact_dup_resolution(self) -> list:
        """Build a (photo, verdict) plan: keep the best copy of every exact
        (byte-identical) duplicate group, archive the rest. Reuses the same
        (-quality, filepath) ranking the verdict engine uses."""
        plan = []
        for c in self._all_clusters:
            if not c.is_exact_dup_group:
                continue
            members = self._cluster_photos.get(c.id, [])
            if not members:
                continue
            ranked = sorted(members, key=lambda p: (-p.quality_score, p.filepath))
            for i, p in enumerate(ranked):
                plan.append((p, Verdict.KEEP if i == 0 else Verdict.ARCHIVE))
        return plan

    def _apply_resolution(self, plan: list):
        for p, v in plan:
            p.verdict = v
            p.user_override = True
            widget = self._thumb_widgets.get(p.id)
            if widget:
                widget.update_verdict(v)
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _resolve_exact_duplicates(self):
        plan = self._plan_exact_dup_resolution()
        if not plan:
            QMessageBox.information(
                self, "No exact duplicates",
                "There are no exact (byte-identical) duplicate groups to "
                "resolve.")
            return
        groups = sum(1 for _, v in plan if v == Verdict.KEEP)
        archived = sum(1 for _, v in plan if v == Verdict.ARCHIVE)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Resolve exact duplicates?")
        box.setText(
            f"Keep the best copy of {groups} exact-duplicate group(s) and "
            f"set the other {archived} aside?\n\n"
            "Those copies move to the folder for duplicates when you sort "
            "(reversible). Nothing moves until you click Apply Changes.")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.Yes)
        if box.exec() != QMessageBox.Yes:
            return
        self._apply_resolution(plan)

    # ── Best-of shortlist + export (O2) ──────────────────

    def _keep_best_per_event(self):
        from app.core.shortlist import select_best_per_event
        best = select_best_per_event(self._all_photos(), 1)
        if not best:
            QMessageBox.information(
                self, "Nothing to shortlist", "There are no photos to shortlist.")
            return
        events = len({p.event_id for p in best})
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Keep the best of each event?")
        box.setText(
            f"Mark the best photo from each of {events} event(s) as KEEP "
            f"({len(best)} photo(s))?\n\nOther photos keep their current "
            "state. Nothing moves until you click Apply Changes.")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.Yes)
        if box.exec() != QMessageBox.Yes:
            return
        self._apply_bulk_verdict(best, Verdict.KEEP)

    def _export_keepers(self):
        keepers = [p for p in self._all_photos() if p.verdict == Verdict.KEEP]
        if not keepers:
            QMessageBox.information(
                self, "No keepers yet",
                "No photos are marked KEEP. Shortlist some first, then export.")
            return
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a folder to copy the keepers into")
        if not folder:
            return
        from app.core.file_ops import export_photos
        copied, errors = run_with_progress(
            self, "Copying your kept photos…",
            lambda report: export_photos(keepers, folder, report))
        msg = f"Copied {copied} keeper(s) to:\n{folder}\n\nYour originals are untouched."
        if errors:
            msg += f"\n\n{errors} photo(s) could not be copied."
        QMessageBox.information(self, "Export complete", msg)

    def _mark_reviewed(self):
        if 0 <= self._current_cluster_idx < len(self._clusters):
            cluster = self._clusters[self._current_cluster_idx]
            cluster.reviewed = True
            self._update_cluster_list_item()
            self.review_state_changed.emit()
            self._next_cluster()

    def _apply_cluster(self):
        """Apply changes for the current cluster only."""
        if 0 <= self._current_cluster_idx < len(self._clusters):
            cluster = self._clusters[self._current_cluster_idx]
            self.apply_cluster_requested.emit(cluster.id)

    def mark_cluster_applied(self, cluster_id: str):
        """Mark a cluster as applied and navigate to next cluster."""
        for cluster in self._all_clusters:
            if cluster.id == cluster_id:
                cluster.applied = True
                break
        self._update_cluster_list_item()
        self._next_cluster()

    # ── Navigation ───────────────────────────────────────

    def _next_cluster(self):
        if self._current_cluster_idx < len(self._clusters) - 1:
            self._cluster_list.setCurrentRow(self._current_cluster_idx + 1)

    def _prev_cluster(self):
        if self._current_cluster_idx > 0:
            self._cluster_list.setCurrentRow(self._current_cluster_idx - 1)

    def _select_next_photo(self):
        idx = self._selected_photo_index()
        photos = self._get_current_photos()
        if idx < len(photos) - 1:
            self._select_photo(photos[idx + 1].id)

    def _select_prev_photo(self):
        idx = self._selected_photo_index()
        photos = self._get_current_photos()
        if idx > 0:
            self._select_photo(photos[idx - 1].id)

    def _select_photo_below(self):
        self._move_selection_by_rows(1)

    def _select_photo_above(self):
        self._move_selection_by_rows(-1)

    def _move_selection_by_rows(self, direction: int):
        """Move the grid selection up/down by one full row (UX-12)."""
        photos = self._get_current_photos()
        if not photos:
            return
        idx = self._selected_photo_index()
        cols = self._laid_out_columns
        target = idx + direction * cols
        target = max(0, min(target, len(photos) - 1))
        if target != idx:
            self._select_photo(photos[target].id)

    # ── Status updates ───────────────────────────────────

    def _update_global_counts(self):
        keep = archive = delete = review = 0
        for photos in self._cluster_photos.values():
            for p in photos:
                if p.verdict == Verdict.KEEP:
                    keep += 1
                elif p.verdict == Verdict.ARCHIVE:
                    archive += 1
                elif p.verdict == Verdict.DELETE:
                    delete += 1
                else:
                    review += 1
        self._keep_label.setText(f"{keep} KEEP")
        self._archive_label.setText(f"{archive} SET ASIDE")
        self._delete_label.setText(f"{delete} DELETE")
        self._review_label.setText(f"{review} REVIEW")
        # Live count of captured, actionable decisions on the Apply button, so
        # the user sees exactly how much is pending before committing.
        actionable = keep + archive + delete
        self._apply_btn.setText(
            f"Apply Changes ({actionable})" if actionable else "Apply Changes")
        # Interim-delete button reflects how many are queued for the Recycle Bin.
        self._delete_now_btn.setText(
            f"Delete Marked ({delete})" if delete else "Delete Marked")
        self._delete_now_btn.setEnabled(delete > 0)
        self._update_review_progress()

    def _update_review_progress(self):
        """Overall 'N of M groups reviewed' indicator (FEAT-05)."""
        total = len(self._all_clusters)
        reviewed = sum(1 for c in self._all_clusters if getattr(c, "reviewed", False))
        self._progress_label.setText(
            f"{reviewed} of {total} groups reviewed" if total else "")

    def _update_cluster_list_item(self):
        if 0 <= self._current_cluster_idx < len(self._clusters):
            cluster = self._clusters[self._current_cluster_idx]
            photos = self._cluster_photos.get(cluster.id, [])
            keep = sum(1 for p in photos if p.verdict == Verdict.KEEP)
            delete = sum(1 for p in photos if p.verdict == Verdict.DELETE)
            cluster.keep_count = keep
            cluster.delete_count = delete

            item = self._cluster_list.item(self._current_cluster_idx)
            if item:
                item.setText(cluster_display_label(cluster))

    def get_all_photos(self) -> list[Photo]:
        """Return all photos across all clusters for persistence."""
        result = []
        for photos in self._cluster_photos.values():
            result.extend(photos)
        return result

    def get_all_clusters(self) -> list[Cluster]:
        """Return review-state clusters for persistence."""
        return list(self._all_clusters)
