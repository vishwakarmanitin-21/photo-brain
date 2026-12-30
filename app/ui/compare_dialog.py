"""Side-by-side compare view for choosing the best of a group of near-dupes."""
from typing import Mapping

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QWidget, QFrame, QDialogButtonBox, QApplication, QCheckBox,
)
from PySide6.QtGui import QImage
from PySide6.QtCore import QObject, QRectF, QRunnable, QThreadPool, Qt, Signal

from app.core.models import Face, Photo, Verdict
from app.ui import theme
from app.ui.face_marks import face_marks
from app.ui.face_strip import FaceStrip
from app.core.scoring import best_first
from app.core.video import length_text
from app.ui.image_loading import load_bounded_image, load_full_image, upright_size
from app.ui.zoom_pan_view import ZoomPanView

# Panel image size limits (logical px). The actual size follows the screen:
# up to four photos fit side by side without scrolling (UX-20).
MIN_IMAGE_PX = 320
MAX_IMAGE_PX = 900
_AROUND_IMAGE = 380     # height of the header, stats, buttons and window frame


def fit_image_px(count: int, avail_w: int, avail_h: int) -> int:
    """Largest square image size so min(count, 4) panels fit the screen."""
    per_row = max(1, min(count, 4))
    by_width = (avail_w - 120) // per_row - 30
    by_height = avail_h - _AROUND_IMAGE
    return max(MIN_IMAGE_PX, min(MAX_IMAGE_PX, by_width, by_height))


class _Loaded(QObject):
    done = Signal(str, bool, QImage)  # photo id, full resolution?, image


class _LoadTask(QRunnable):
    """Decode one photo off the UI thread: bounded (or full), upright, any format."""

    def __init__(self, photo: Photo, max_dim: int, relay: _Loaded, full: bool = False):
        super().__init__()
        self.photo, self.max_dim, self.relay, self.full = photo, max_dim, relay, full

    def run(self):
        path, at = self.photo.filepath, self.photo.picture_at
        image = load_full_image(path, at) if self.full else load_bounded_image(path, self.max_dim, at)
        try:
            self.relay.done.emit(self.photo.id, self.full, image)
        except RuntimeError:
            pass  # the dialog closed before this decode finished — nothing to update


def _fmt_size(n: float) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _rating(score: float) -> int:
    return max(0, min(100, round(score * 100)))


class _PhotoPanel(QFrame):
    """One photo in the compare row: large image, stats, verdict buttons."""

    only_this_requested = Signal()      # keep this one and set the others aside

    def __init__(self, photo: Photo, is_best: bool, image_px: int, reason: str = "", parent=None,
                 quick: bool = False):
        super().__init__(parent)
        self.photo = photo
        self._also_btn: QPushButton | None = None
        self._image_px = image_px
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)

        # Zoomable image, filled in by a background decode (set_image) — never
        # decoded on the UI thread (UX-20). Zoom/pan here is mirrored onto the
        # other photos by the dialog (FEAT-07).
        self._image = ZoomPanView()
        self._image.setFixedSize(image_px, image_px)
        self._image.setAccessibleName(photo.filename)
        layout.addWidget(self._image)

        star = "★ Best  " if is_best else ""
        head = QLabel(f"{star}{photo.filename}")
        head.setStyleSheet("font-weight: bold;" + (
            f" color: {theme.verdict_ink(Verdict.KEEP)};" if is_best else ""))
        head.setAlignment(Qt.AlignCenter)
        layout.addWidget(head)

        if reason:
            why = QLabel(reason)
            why.setAlignment(Qt.AlignCenter)
            layout.addWidget(why)

        if not quick:
            self._add_scores(layout)

        self._only_btn = QPushButton("Keep only this one")
        self._only_btn.setToolTip("Keeps this shot and sets the others shown here aside")
        theme.style_primary(self._only_btn)
        self._only_btn.setAccessibleName(f"Keep only {photo.filename}")
        self._only_btn.setAutoDefault(False)
        self._only_btn.clicked.connect(self.only_this_requested.emit)
        layout.addWidget(self._only_btn)

        btn_row = QHBoxLayout()
        if quick:
            self._also_btn = QPushButton()
            self._also_btn.setAutoDefault(False)
            theme.style_secondary(self._also_btn)
            self._also_btn.clicked.connect(
                lambda: self._set(Verdict.ARCHIVE if self.photo.verdict == Verdict.KEEP else Verdict.KEEP))
            btn_row.addWidget(self._also_btn)
        for label, verdict in () if quick else [("Keep", Verdict.KEEP),
                                                ("Set aside", Verdict.ARCHIVE),
                                                ("Delete", Verdict.DELETE)]:
            btn = QPushButton(label)
            btn.setAutoDefault(False)
            btn.setAccessibleName(f"{label}: {photo.filename}")
            theme.style_verdict(btn, verdict)
            btn.clicked.connect(lambda _=False, v=verdict: self._set(v))
            btn_row.addWidget(btn)
        layout.addLayout(btn_row)

        self._verdict_label = QLabel()
        self._verdict_label.setAlignment(Qt.AlignCenter)
        self._verdict_label.setStyleSheet("font-size: 12px; font-weight: bold;")
        layout.addWidget(self._verdict_label)

        self._refresh()

    def _add_scores(self, layout: QVBoxLayout) -> None:
        photo = self.photo
        stats = [f"Quality {_rating(photo.quality_score)}/100",
                 _fmt_size(photo.file_size),
                 length_text(photo.duration) if photo.is_video else f"sharp {photo.sharpness:.0f}"]
        if photo.face_count:
            stats.append(f"{photo.face_count} face"
                         + ("s" if photo.face_count > 1 else ""))
        info = QLabel("  ·  ".join(stats))
        theme.style_text(info, theme.SMALL_PT, soft=True)
        info.setAlignment(Qt.AlignCenter)
        layout.addWidget(info)

        # People-photo likability signals — Compare is where you pick between
        # two shots of the same moment, so surface the eyes/smile/facing data
        # that decides which is the keeper.
        if photo.face_count:
            people = QLabel(
                f"eyes {round(photo.eyes_open_score * 100)}%  ·  "
                f"smile {round(photo.smile_score * 100)}%  ·  "
                f"natural {round(photo.expression_naturalness * 100)}%  ·  "
                f"facing {round(photo.head_pose_frontal * 100)}%"
            )
            theme.style_text(people, theme.SMALL_PT, soft=True)
            people.setAlignment(Qt.AlignCenter)
            layout.addWidget(people)

    @property
    def view(self) -> ZoomPanView:
        return self._image

    def set_image(self, image: QImage, full: bool = False):
        if image.isNull():
            if not full:
                self._image.set_message("(preview unavailable)")
            return
        # Decoded at screen pixels (panel size x devicePixelRatio) so it is
        # sharp on a scaled display; the full-resolution decode replaces it
        # without moving the view when the user zooms in.
        size = image.size() if self.photo.is_video else upright_size(self.photo.filepath)
        self._image.set_image(image, size, keep_view=full)

    def _set(self, verdict: Verdict):
        self.photo.verdict = verdict
        self.photo.user_override = True
        self._refresh()
        theme.announce(self, f"{self.photo.filename}: {theme.VERDICT_LABEL[verdict]}")

    def _refresh(self):
        if self._also_btn is not None:
            text = "Set aside" if self.photo.verdict == Verdict.KEEP else "Keep this one too"
            self._also_btn.setText(text)
            self._also_btn.setAccessibleName(f"{text}: {self.photo.filename}")
        color = theme.verdict_ink(self.photo.verdict)
        self._verdict_label.setText(theme.VERDICT_LABEL[self.photo.verdict])
        self._verdict_label.setStyleSheet(
            f"font-size: 12px; font-weight: bold; color: {color};")
        self.setStyleSheet(
            f"_PhotoPanel {{ border: 3px solid {color}; border-radius: 6px; }}")


class CompareDialog(QDialog):
    """Show a group's photos side by side so the keeper is obvious.

    Verdicts set here are written straight onto the shared Photo objects;
    the caller refreshes the review grid on close.
    """

    def __init__(self, photos: list[Photo], parent=None, image_px: int | None = None,
                 note: str = "", reasons: dict[str, str] | None = None,
                 names: Mapping[str, Mapping[Face, str]] | None = None,
                 groups: Mapping[str, Mapping[Face, int]] | None = None, quick: bool = False):
        """By photo id: `names` says whose the faces are where that is known, `groups` gives
        one person's faces the same number. `quick`: choosing a photo closes the window,
        and there are no scores and no Delete."""
        super().__init__(parent)
        self.setWindowTitle("Compare photos")
        self._quick = quick
        screen = (parent.screen() if parent is not None else None) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        self._strip = FaceStrip(photos, names, groups)
        # Beside the faces the photos may get smaller, but not too small to compare.
        room = fit_image_px(len(photos), avail.width(), avail.height() - self._strip.wanted_height())
        show_strip = self._strip.people > 0 and (
            avail.height() - self._strip.wanted_height() - _AROUND_IMAGE >= MIN_IMAGE_PX)
        if image_px is None:
            image_px = room if show_strip else fit_image_px(len(photos), avail.width(), avail.height())
        per_row = min(len(photos), 4)
        self.resize(min(avail.width() - 40, (image_px + 40) * per_row + 60),
                    min(avail.height() - 40, image_px + 350 + (self._strip.wanted_height() if show_strip else 0)))

        # The mark never contradicts what is kept: how people look can outweigh the score.
        ranked = sorted(photos, key=lambda p: (p.verdict != Verdict.KEEP, best_first(p)))
        best_id = ranked[0].id if len(ranked) > 1 else None

        layout = QVBoxLayout(self)
        header = QLabel(
            "Keep the one you like best. Turn the wheel to zoom and drag to move: every photo follows."
            if quick else
            "Pick the keeper with “Keep only this one”, or set each photo, then close. "
            "Ctrl+Z afterwards undoes it. Wheel to zoom, drag to pan, "
            "double-click for 100% — every photo follows, so you compare the same spot.")
        theme.style_text(header, soft=True)
        layout.addWidget(header)
        if note:
            notice = QLabel(note)
            theme.style_text(notice, bold=True)
            layout.addWidget(notice)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        self._panels = []
        for p in photos:
            panel = _PhotoPanel(p, is_best=(p.id == best_id), image_px=image_px,
                                reason=(reasons or {}).get(p.id, ""), quick=quick)
            self._panels.append(panel)
            panel.only_this_requested.connect(lambda chosen=panel: self._keep_only(chosen))
            row.addWidget(panel)
        scroll.setWidget(row_widget)
        layout.addWidget(scroll, stretch=1)
        self._strip.setFixedHeight(self._strip.wanted_height())
        self._strip.face_clicked.connect(self._look_at_person)
        layout.addWidget(self._strip)
        self._strip.setVisible(show_strip)      # only now: without a parent it would be a window

        # Decode every photo in the background; panels fill in as they land.
        self._relay = _Loaded()
        self._relay.done.connect(self._on_loaded)
        decode_px = int(image_px * screen.devicePixelRatio())
        for p in photos:
            QThreadPool.globalInstance().start(_LoadTask(p, decode_px, self._relay))

        # Linked zoom/pan (FEAT-07): a change in one photo is mirrored on the
        # others; zooming past the loaded resolution fetches full-size decodes.
        self._full_requested = False
        for panel in self._panels:
            panel.view.view_changed.connect(
                lambda z, x, y, src=panel: self._mirror_view(src, z, x, y))
            panel.view.wants_full_resolution.connect(self._load_full_resolution)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        self._faces_check = QCheckBox("Show the faces PhotoBrain found")
        theme.style_check(self._faces_check)
        self._faces_check.setToolTip("Green: fine. Red: a problem, named under the box. Gray: a passer-by.")
        self._faces_check.setVisible(any(p.faces for p in photos))
        self._faces_check.toggled.connect(self._show_faces)
        self._strip_check = QCheckBox("Show everybody's face")
        theme.style_check(self._strip_check)
        self._strip_check.setToolTip("Each person's face enlarged, shot under shot. Click one to see it large in every photo.")
        self._strip_check.setVisible(self._strip.people > 0)
        self._strip_check.setChecked(show_strip)
        self._strip_check.toggled.connect(self._strip.setVisible)
        bottom = QHBoxLayout()
        bottom.addWidget(self._strip_check)
        bottom.addSpacing(12)
        bottom.addWidget(self._faces_check)
        bottom.addWidget(buttons, 1)
        layout.addLayout(bottom)

    def _show_faces(self, on: bool):
        for panel in self._panels:
            panel.view.set_marks(face_marks(panel.photo) if on else [])

    def _look_at_person(self, faces: Mapping[str, Face]):
        """Zoom every photo to the same person's face."""
        for panel in self._panels:
            face = faces.get(panel.photo.id)
            if face is not None:
                panel.view.look_at(QRectF(face.x, face.y, face.width, face.height))

    def _keep_only(self, chosen: _PhotoPanel):
        for panel in self._panels:
            panel._set(Verdict.KEEP if panel is chosen else Verdict.ARCHIVE)
        if self._quick:
            self.accept()

    def _mirror_view(self, source, relative_zoom: float, cx: float, cy: float):
        for panel in self._panels:
            if panel is not source:
                panel.view.set_view(relative_zoom, cx, cy)

    def _load_full_resolution(self):
        if self._full_requested:
            return
        self._full_requested = True
        for panel in self._panels:
            QThreadPool.globalInstance().start(_LoadTask(panel.photo, 0, self._relay, full=True))

    def _on_loaded(self, photo_id: str, full: bool, image: QImage):
        for panel in self._panels:
            if panel.photo.id == photo_id:
                panel.set_image(image, full=full)
