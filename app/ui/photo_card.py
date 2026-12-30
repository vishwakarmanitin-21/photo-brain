"""A photo's card in the detailed review: its picture, its numbers and its decision."""
import math

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from app.core.auto_shortlist import Suggestion, explain
from app.core.models import DupType, FaceDistance, Photo, Verdict
from app.core.review_rules import EXPR_EYES_SHUT_MAX, EXPR_FRONTAL_MIN, _format_size, quality_rating_100
from app.core.video import length_text
from app.ui import theme
from app.ui.theme import VERDICT_LABEL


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

# Behind white text. For text and frames on the window: theme.verdict_ink().
COLOR_KEEP = theme.VERDICT_COLOR[Verdict.KEEP]
COLOR_ARCHIVE = theme.VERDICT_COLOR[Verdict.ARCHIVE]
COLOR_DELETE = theme.VERDICT_COLOR[Verdict.DELETE]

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


def card_size(display_size: int) -> QSize:
    """A card holds a square for the picture; the rest is text and buttons."""
    return QSize(display_size + 16, display_size + 132)


class ThumbnailWidget(QFrame):
    """Single photo thumbnail with verdict indicator and selection."""

    clicked = Signal(str)  # photo_id
    verdict_changed = Signal(str, str)  # photo_id, verdict_value
    hovered = Signal(str)  # photo_id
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
        self._display_size = BASE_THUMB_SIZE
        self._source_pixmap = QPixmap()
        self.setFixedSize(card_size(BASE_THUMB_SIZE))
        self.setCursor(Qt.PointingHandCursor)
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
        if self.photo.is_video:
            name = f"▶ {length_text(self.photo.duration)}  {name}"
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
        soft = theme.muted(self.palette()).name()
        info_label = QLabel(" | ".join(info_parts))
        info_label.setStyleSheet(f"font-size: 9px; color: {soft};")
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
            cue_color = soft
            if warn:
                cue_text += "  ·  " + " / ".join(warn)
                cue_color = theme.verdict_ink(Verdict.DELETE)  # this face has a problem worth seeing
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
            f"QPushButton:hover {{ background-color: #1B5E20; }}"
        )
        self._keep_btn.setToolTip("Keep (shortcut: K)")
        self._keep_btn.clicked.connect(lambda: self._on_verdict_btn(Verdict.KEEP))
        btn_row.addWidget(self._keep_btn)

        self._archive_btn = QPushButton("Set aside")
        self._archive_btn.setFixedHeight(22)
        self._archive_btn.setStyleSheet(
            f"QPushButton {{ font-size: 9px; padding: 1px 6px; "
            f"background-color: {COLOR_ARCHIVE}; color: white; border-radius: 3px; }}"
            f"QPushButton:hover {{ background-color: #8A3D00; }}"
        )
        self._archive_btn.setToolTip("Set aside (shortcut: A)")
        self._archive_btn.clicked.connect(lambda: self._on_verdict_btn(Verdict.ARCHIVE))
        btn_row.addWidget(self._archive_btn)

        self._delete_btn = QPushButton("Delete")
        self._delete_btn.setFixedHeight(22)
        self._delete_btn.setStyleSheet(
            f"QPushButton {{ font-size: 9px; padding: 1px 6px; "
            f"background-color: {COLOR_DELETE}; color: white; border-radius: 3px; }}"
            f"QPushButton:hover {{ background-color: #B71C1C; }}"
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
        # One size for every photo, loaded or not, so nothing jumps (UX-25).
        self.setFixedSize(card_size(display_size))
        self._image_label.setFixedSize(display_size, display_size)
        if pixmap.isNull():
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

        self._image_label.setPixmap(scaled)
        self._image_label.setText("")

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

    def _style_action_button(self, btn, verdict: Verdict, active: bool):
        """The active verdict button is filled and ringed; the others are quiet
        outlines — so the row both shows the current decision and lets you
        change it in one click."""
        color, ink = theme.VERDICT_COLOR[verdict], theme.verdict_ink(verdict)
        if active:
            btn.setStyleSheet(
                f"QPushButton {{ font-size: 9px; padding: 2px 6px; "
                f"background-color: {color}; color: white; font-weight: bold; "
                f"border: 2px solid #ffffff; border-radius: 3px; }}"
            )
        else:
            btn.setStyleSheet(
                f"QPushButton {{ font-size: 9px; padding: 2px 6px; "
                f"background-color: transparent; color: {ink}; "
                f"border: 1px solid {ink}; border-radius: 3px; }}"
                f"QPushButton:hover {{ background-color: {color}; color: white; }}"
            )

    def _update_style(self):
        verdict = self.photo.verdict
        color, ink = theme.VERDICT_COLOR[verdict], theme.verdict_ink(verdict)
        tint = VERDICT_TINT.get(verdict, "palette(base)")
        decided = verdict != Verdict.REVIEW

        # Card frame: a thick solid colour when decided; a dashed grey frame
        # while still undecided, so "needs a decision" reads differently from
        # "handled". Selection wins with a bold blue frame — it's the photo the
        # keyboard (K/A/D, arrows) acts on — while the verdict still shows
        # through the card tint and chip.
        if self._selected:
            border = f"4px solid {theme.accent()}"
        elif decided:
            border = f"5px solid {ink}"
        else:
            border = f"3px dashed {ink}"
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
                f"QLabel {{ background-color: transparent; color: {ink}; "
                f"font-size: 12px; font-weight: bold; padding: 2px 9px; "
                f"border: 2px dashed {ink}; border-radius: 9px; }}"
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
        self._style_action_button(self._keep_btn, Verdict.KEEP, verdict == Verdict.KEEP)
        self._style_action_button(self._archive_btn, Verdict.ARCHIVE, verdict == Verdict.ARCHIVE)
        self._style_action_button(self._delete_btn, Verdict.DELETE, verdict == Verdict.DELETE)

    def picture(self) -> QPixmap:
        return self._source_pixmap

    def mousePressEvent(self, event):
        self.clicked.emit(self.photo.id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """View the photo full size inside the app (FEAT-07). The Windows
        viewer is still one key away there (O)."""
        self.open_requested.emit(self.photo.id)
        super().mouseDoubleClickEvent(event)

    def enterEvent(self, event):
        self.hovered.emit(self.photo.id)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.unhovered.emit()
        super().leaveEvent(event)
