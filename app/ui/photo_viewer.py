"""Full-size photo viewer (FEAT-07): look at one photo large, zoom to 100%
and pan to check focus and eyes, flick through the grid with the arrow keys,
and decide with K/A/D — without leaving the app.

Opens instantly with a screen-sized decode; the full-resolution decode is
loaded in the background only when the view needs more pixels than that
(zooming past the screen-sized copy). Neighbouring photos are prefetched so
←/→ feels immediate. Widgets only — decisions go back through callbacks so
the review screen stays the single owner of verdicts and undo.
"""
import math
import os
from collections import OrderedDict
from typing import Callable, Optional, Sequence

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout

from app.core.models import Photo, Verdict
from app.core.video import length_text
from app.ui import theme
from app.ui.face_marks import face_marks
from app.ui.image_loading import load_bounded_image, load_full_image, upright_size
from app.ui.zoom_pan_view import WHEEL_STEP, ZoomPanView

_KEY_VERDICT = {
    Qt.Key_K: Verdict.KEEP, Qt.Key_A: Verdict.ARCHIVE, Qt.Key_D: Verdict.DELETE,
    Qt.Key_Delete: Verdict.DELETE, Qt.Key_R: Verdict.REVIEW,
}
SCREEN_CACHE = 7   # screen-sized decodes kept (current + neighbours)
PREFETCH = (1, -1, 2)
SKIP_MS = 5000

VIEWER_HELP = ("←/→ previous/next  ·  K keep · A set aside · D delete · R undecided  ·  Ctrl+Z undo  ·  "
               "Space or double-click: fit ↔ 100%  ·  wheel or +/−: zoom  ·  drag: pan  ·  "
               "F: show faces  ·  O: open in Windows  ·  Esc: back to the grid")


VIDEO_HELP = ("Space or double-click: play and pause  ·  , and . : 5 seconds back or on  ·  ←/→ previous/next  ·  "
              "K keep · A set aside · D delete · R undecided  ·  Ctrl+Z undo  ·  O: open in Windows  ·  "
              "Esc: back to the grid")

# In the final check, where buttons say the rest.
QUICK_HELP = "Turn the wheel or double-click to zoom, drag to move.  ←/→ previous and next, F shows the faces, Esc closes."
QUICK_VIDEO_HELP = "Space plays and pauses.  ←/→ previous and next, Esc closes."


class _Loaded(QObject):
    done = Signal(str, str, QImage)  # photo id, kind ("screen" | "full"), image


class _Load(QRunnable):
    def __init__(self, photo: Photo, kind: str, max_px: int, relay: _Loaded):
        super().__init__()
        self.photo, self.kind, self.max_px, self.relay = photo, kind, max_px, relay

    def run(self):
        path, at = self.photo.filepath, self.photo.picture_at
        image = load_full_image(path, at) if self.kind == "full" else load_bounded_image(path, self.max_px, at)
        try:
            self.relay.done.emit(self.photo.id, self.kind, image)
        except RuntimeError:
            pass  # viewer closed before this finished


class PhotoViewer(QDialog):
    def __init__(self, photos: list[Photo], start_index: int = 0,
                 on_verdict=None, on_undo=None, parent=None, reason_for=None, names_for=None, on_swap=None,
                 quick: bool = False, swap_text: Optional[Callable[[Photo], str]] = None,
                 shots_of: Optional[Callable[[Photo], Sequence[Photo]]] = None):
        """`quick`, for the final check: buttons to decide with, no scores and no Delete.
        `swap_text` names the button for `on_swap`; empty where there is nothing to swap.
        `shots_of` gives the similar shots a photo stands among: they are counted
        together, and the zoom stays while flicking through them."""
        super().__init__(parent)
        self._quick = quick
        self._swap_text = swap_text or (lambda photo: "")
        self._shots_of = shots_of or (lambda photo: ())
        self._carried: Optional[tuple[float, float, float]] = None     # the zoom of the shot before
        self.setWindowTitle("PhotoBrain — photo")
        self.setWindowFlags(self.windowFlags() | Qt.Window | Qt.WindowMaximizeButtonHint)
        self._photos = photos
        self._index = max(0, min(start_index, len(photos) - 1))
        self._on_verdict = on_verdict
        self._on_undo = on_undo
        self._on_swap = on_swap     # keep this one instead of the kept shot of its moment
        self._reason_for = reason_for or (lambda photo: "")
        self._names_for = names_for or (lambda photo: {})     # whose the faces are, by face
        self._faces_shown = False
        self._screen_images: OrderedDict[str, QImage] = OrderedDict()
        self._natural: dict[str, QSize] = {}
        self._pending: set[tuple[str, str]] = set()
        self._relay = _Loaded()
        self._relay.done.connect(self._on_loaded)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        top = QHBoxLayout()
        self._title = QLabel()
        self._title.setStyleSheet("font-size: 14px; font-weight: bold;")
        self._verdict = QLabel()
        self._verdict.setStyleSheet("font-size: 14px; font-weight: bold;")
        self._zoom_label = QLabel()
        top.addWidget(self._title, 1)
        self._play_btn = QPushButton("▶  Play video")
        theme.style_primary(self._play_btn)
        self._play_btn.setFocusPolicy(Qt.NoFocus)
        self._play_btn.setAutoDefault(False)
        self._play_btn.clicked.connect(self._play)
        top.addWidget(self._play_btn)
        top.addSpacing(16)
        top.addWidget(self._verdict)
        top.addSpacing(16)
        top.addWidget(self._zoom_label)
        layout.addLayout(top)
        self._view = ZoomPanView()
        self._view.view_changed.connect(lambda *_: self._update_zoom_label())
        self._view.wants_full_resolution.connect(self._load_full_for_current)
        self._view.installEventFilter(self)
        self._video = None      # made when the first video is played
        self._body = QStackedWidget()
        self._body.addWidget(self._view)
        layout.addWidget(self._body, 1)
        self._help = QLabel()
        theme.style_text(self._help, theme.SMALL_PT, soft=True)
        if quick:
            layout.addLayout(self._build_buttons())
        else:
            layout.addWidget(self._help)

        screen = (parent.screen() if parent is not None else None)
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(avail.width(), avail.height())
            self._screen_px = math.ceil(max(avail.width(), avail.height()) * screen.devicePixelRatio())
        else:
            self.resize(1400, 900)
            self._screen_px = 2400
        self.setWindowState(Qt.WindowMaximized)
        self._show_current()

    def _build_buttons(self) -> QHBoxLayout:
        def button(text: str, style: Callable, tip: str, on_click: Callable) -> QPushButton:
            made = QPushButton(text)
            style(made)
            made.setToolTip(tip)
            made.setFocusPolicy(Qt.NoFocus)     # the keys belong to the photo
            made.setAutoDefault(False)
            made.clicked.connect(lambda _=False: on_click())
            return made

        self._back_btn = button("‹  Previous", theme.style_secondary, "The photo before (←)", lambda: self._go(-1))
        self._next_btn = button("Next  ›", theme.style_secondary, "The next photo (→)", lambda: self._go(1))
        self._side_btn = button("", theme.style_secondary, "", self._change_side)
        self._swap_btn = button("", theme.style_primary, "Keep this shot and set the others of its moment aside (S)", self._swap)
        close = button("Close", theme.style_secondary, "Back to the final check (Esc)", self.accept)
        self._help.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # gives way in a narrow window
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._back_btn)
        row.addWidget(self._next_btn)
        row.addSpacing(8)
        row.addWidget(self._help, 1)
        for widget in (self._side_btn, self._swap_btn, close):
            row.addWidget(widget)
        return row

    # ── public ──
    def current_photo(self) -> Photo:
        return self._photos[self._index]

    # ── loading ──
    def _request(self, photo: Photo, kind: str):
        key = (photo.id, kind)
        if key in self._pending:
            return
        self._pending.add(key)
        QThreadPool.globalInstance().start(_Load(photo, kind, self._screen_px, self._relay))

    def _natural_size(self, photo: Photo) -> QSize:
        if photo.id not in self._natural:
            if photo.is_video:
                return self._screen_images[photo.id].size()     # shown as large as it is
            self._natural[photo.id] = upright_size(photo.filepath)
        return self._natural[photo.id]

    def _on_loaded(self, photo_id: str, kind: str, image: QImage):
        self._pending.discard((photo_id, kind))
        current = self.current_photo()
        if kind == "screen":
            self._screen_images[photo_id] = image
            self._screen_images.move_to_end(photo_id)
            while len(self._screen_images) > SCREEN_CACHE:
                self._screen_images.popitem(last=False)
            if photo_id == current.id and not self._view.has_image():
                self._show_image(image)
                self._update_zoom_label()
        elif photo_id == current.id:
            # Swap in full resolution without moving the view.
            self._view.set_image(image, self._natural_size(current), keep_view=True)

    def _show_image(self, image: QImage):
        self._view.set_image(image, self._natural_size(self.current_photo()))
        if self._carried is not None:
            self._view.set_view(*self._carried)
            self._carried = None

    def _load_full_for_current(self):
        if not self._view.loaded_is_full_resolution() and not self.current_photo().is_video:
            self._request(self.current_photo(), "full")

    # ── playing a video ──
    def _play(self):
        """Play the current video, or pause it."""
        if self._is_playing():
            self._video.toggle()
            return
        if self._video is None:
            from app.ui.video_pane import VideoPane     # the player is only loaded when needed
            self._video = VideoPane()
            self._video.failed.connect(self._cannot_play)
            self._body.addWidget(self._video)
        self._body.setCurrentWidget(self._video)
        self._play_btn.hide()
        self._video.play(self.current_photo().filepath)

    def _is_playing(self) -> bool:
        return self._video is not None and self._body.currentWidget() is self._video

    def _stop_video(self):
        if self._video is not None:
            self._video.close_file()
        self._body.setCurrentWidget(self._view)

    def _cannot_play(self):
        self._stop_video()
        self._play_btn.show()
        self._open_in_windows()

    def _open_in_windows(self):
        path = self.current_photo().filepath
        if os.path.isfile(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def eventFilter(self, watched, event):
        if watched is self._view and event.type() == QEvent.MouseButtonDblClick and self.current_photo().is_video:
            self._play()
            return True
        return super().eventFilter(watched, event)

    def done(self, result):
        self._stop_video()
        super().done(result)

    # ── display ──
    def _toggle_faces(self):
        self._faces_shown = not self._faces_shown
        self._mark_faces()

    def _mark_faces(self):
        self._view.set_marks(face_marks(self.current_photo(), self._names_for(self.current_photo())) if self._faces_shown else [])

    def _show_current(self):
        photo = self.current_photo()
        self._stop_video()
        self._play_btn.setVisible(photo.is_video)
        if self._quick:
            self._help.setText(QUICK_VIDEO_HELP if photo.is_video else QUICK_HELP)
        else:
            text = VIDEO_HELP if photo.is_video else VIEWER_HELP
            self._help.setText(f"S: keep this one instead of the kept shot  ·  {text}" if self._on_swap else text)
        self._mark_faces()
        cached = self._screen_images.get(photo.id)
        if cached is not None and not cached.isNull():
            self._show_image(cached)
        elif cached is not None:
            self._view.set_message("(preview unavailable)")
        else:
            self._view.set_message("Loading…")
            self._request(photo, "screen")
        for step in PREFETCH:
            j = self._index + step
            if 0 <= j < len(self._photos) and self._photos[j].id not in self._screen_images:
                self._request(self._photos[j], "screen")
        self._update_info()

    def _update_info(self):
        photo = self.current_photo()
        quality = max(0, min(100, round((photo.quality_score or 0) * 100)))
        about = f"Video, {length_text(photo.duration)}" if photo.is_video else "" if self._quick else f"Quality {quality}/100"
        who = ", ".join(dict.fromkeys(self._names_for(photo).values()))
        self._title.setText("   ·   ".join(text for text in (
            self._place(photo), photo.filename, about, who) if text))
        color = theme.verdict_ink(photo.verdict)
        reason = self._reason_for(photo)
        self._verdict.setText(theme.VERDICT_LABEL[photo.verdict] + (f": {reason}" if reason else ""))
        self._verdict.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {color};")
        self._view.setAccessibleName(f"{self._title.text()}. {self._verdict.text()}")
        theme.announce(self, self._view.accessibleName())
        self._update_zoom_label()
        if self._quick:
            self._update_buttons(photo)

    def _place(self, photo: Photo) -> str:
        shots = [p.id for p in self._shots_of(photo)]
        if photo.id in shots:
            return f"Shot {shots.index(photo.id) + 1} of {len(shots)}"
        return f"{self._index + 1} of {len(self._photos)}"

    def _update_buttons(self, photo: Photo):
        among = len(self._shots_of(photo)) > 1
        kept = photo.verdict == Verdict.KEEP
        self._back_btn.setEnabled(self._index > 0)
        self._next_btn.setEnabled(self._index < len(self._photos) - 1)
        self._side_btn.setText("Set this one aside" if kept else "Keep this one too" if among else "Keep this one")
        self._side_btn.setToolTip("Changes only this photo ({})".format("A" if kept else "K"))
        text = self._swap_text(photo) if self._on_swap else ""
        self._swap_btn.setText(text)
        self._swap_btn.setVisible(bool(text))

    def _change_side(self):
        self._decide(Verdict.ARCHIVE if self.current_photo().verdict == Verdict.KEEP else Verdict.KEEP)

    def _decide(self, verdict: Verdict):
        photo = self.current_photo()
        if self._on_verdict:
            self._on_verdict(photo, verdict)
        else:
            photo.verdict = verdict
            photo.user_override = True
        self._update_info()

    def _swap(self):
        self._on_swap(self.current_photo())
        self._update_info()

    def _update_zoom_label(self):
        if self._view.has_image():
            fit = " (fit)" if self._view.is_fit() else ""
            self._zoom_label.setText(f"{self._view.zoom_percent()}%{fit}")
        else:
            self._zoom_label.setText("")

    def _go(self, step: int):
        new = max(0, min(len(self._photos) - 1, self._index + step))
        if new != self._index:
            together = {p.id for p in self._shots_of(self.current_photo())}
            zoomed = self._view.has_image() and not self._view.is_fit()
            same = self._photos[new].id in together
            # Still loading: what was carried here has not been shown yet, and goes on.
            self._carried = (self._view.view() if zoomed else None if self._view.has_image() else self._carried) if same else None
            self._index = new
            self._show_current()

    # ── keys ──
    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        if key == Qt.Key_Z and mods & Qt.ControlModifier:
            if self._on_undo:
                self._on_undo()
                self._update_info()
        elif key in _KEY_VERDICT and not mods & (Qt.ControlModifier | Qt.AltModifier):
            if not self._quick or key in (Qt.Key_K, Qt.Key_A):
                self._decide(_KEY_VERDICT[key])
        elif key == Qt.Key_S and self._on_swap and not mods & (Qt.ControlModifier | Qt.AltModifier):
            self._swap()
        elif key in (Qt.Key_Right, Qt.Key_PageDown):
            self._go(1)
        elif key in (Qt.Key_Left, Qt.Key_PageUp):
            self._go(-1)
        elif key == Qt.Key_Home:
            self._go(-len(self._photos))
        elif key == Qt.Key_End:
            self._go(len(self._photos))
        elif key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) and self.current_photo().is_video:
            self._play()
        elif key in (Qt.Key_Comma, Qt.Key_Period) and self._is_playing():
            self._video.skip(-SKIP_MS if key == Qt.Key_Comma else SKIP_MS)
        elif key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._view.toggle_fit_actual()
            self._update_zoom_label()
        elif key in (Qt.Key_Plus, Qt.Key_Equal):
            self._view.zoom_by(WHEEL_STEP)
        elif key == Qt.Key_Minus:
            self._view.zoom_by(1 / WHEEL_STEP)
        elif key == Qt.Key_0:
            self._view.fit()
        elif key == Qt.Key_1:
            self._view.actual_size()
        elif key == Qt.Key_F:
            self._toggle_faces()
        elif key == Qt.Key_O:
            self._open_in_windows()
        else:
            super().keyPressEvent(event)  # Esc closes
