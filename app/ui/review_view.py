"""Review view — cluster list + thumbnail grid with keyboard shortcuts."""
import logging
import os

from collections import OrderedDict

from PySide6.QtCore import QTimer, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSlider, QSplitter, QVBoxLayout, QWidget,
)

from app.core.auto_shortlist import Suggestion, explain
from app.core.models import Cluster, Event, FaceDistance, Photo, Verdict
from app.core.review_rules import (
    DUP_FILTER_ALL, DUP_FILTER_OPTIONS, EVENT_FILTER_ALL, EXPR_FILTER_ALL, EXPR_FILTER_OPTIONS, FACE_FILTER_ALL,
    FACE_FILTER_ANY_FACES, FACE_FILTER_CLOSE, FACE_FILTER_FAR, FACE_FILTER_GROUP, FACE_FILTER_NO_FACES,
    MAX_COMPARE, QUALITY_FILTER_ALL, QUALITY_FILTER_LOW, SORT_OPTIONS, VIEW_ALL, VIEW_OPTIONS,
    cluster_display_label, compare_targets, photo_matches_dup, photo_matches_expression, quality_rating_100,
    sort_photos,
)
from app.core.scoring import best_first, is_low_quality
from app.ui import theme
from app.ui.compare_dialog import CompareDialog
from app.ui.dialogs import ShortcutsHelpDialog, run_with_progress
from app.ui.hover_preview import HoverPreview
from app.ui.key_guards import _ACTIVATE_KEYS, _CtrlWheelZoom, _KeyPassthroughGuard, _NAV_KEYS
from app.ui.photo_card import (
    BASE_THUMB_SIZE, COLOR_ARCHIVE, COLOR_DELETE, COLOR_KEEP, MAX_THUMB_SIZE, MIN_THUMB_SIZE, THUMB_CACHE_SIZE,
    ThumbnailWidget, card_size, preview_step, screen_pixels,
)
from app.ui.photo_viewer import PhotoViewer
from app.ui.tile_area import TileArea
from app.ui.wrap_layout import WrapLayout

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

log = logging.getLogger("photobrain.review_view")


# Search waits for a pause in typing before filtering: each filter pass
# rebuilds the group list, so filtering per keystroke made typing stall
# (PERF-07).
SEARCH_DEBOUNCE_MS = 250

# Decoded 200 px thumbnails kept in memory, so switching groups, filters or
# zooming back out re-uses them instead of re-reading every file from disk.
# ~120 KB each.
THUMB_MEMORY_CACHE = 1000
# Sharp pictures kept in memory when zoomed in, in bytes.
PREVIEW_MEMORY = 400_000_000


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
        self._current_cluster_idx = -1
        self._selected_photo_id: str | None = None   # anchor / primary
        self._selected_ids: set[str] = set()          # full multi-selection
        self._thumb_memory: OrderedDict[str, QPixmap] = OrderedDict()  # PERF-07 LRU
        self._current_photos: list[Photo] = []  # in the grid, in display order
        # Which photo ids pass the active filters (None = no filter). Kept so
        # the whole-batch view and batch actions share one filtered set.
        self._passing_photo_ids: set[str] | None = None
        # Verdict-level undo: shadow of the last-checkpointed (verdict,
        # user_override) per photo, and a stack of prior states to restore.
        self._verdict_shadow: dict[str, tuple] = {}
        self._verdict_undo_stack: list[list[tuple]] = []
        self._current_display_size = BASE_THUMB_SIZE  # Current thumbnail display size
        self._preview_pixmaps: OrderedDict[str, QPixmap] = OrderedDict()   # oldest use first
        self._hover_preview = HoverPreview(self)
        self._preview_pixmap_size = 0  # preview step the cached previews are at
        self._zoom_debounce = QTimer(self)
        self._zoom_debounce.setSingleShot(True)
        self._zoom_debounce.setInterval(150)
        self._zoom_debounce.timeout.connect(self._apply_zoom_change)
        # Scrolling asks for sharp pictures once it pauses, not for every row passed.
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(100)
        self._preview_timer.timeout.connect(self._request_previews)
        self._photo_of: dict[str, Photo] = {}
        self._best_photo_id: str | None = None
        self._grid = TileArea(self._make_tile)
        # The cards that exist right now: those on screen and one row around them.
        self._thumb_widgets: dict[str, ThumbnailWidget] = self._grid.tiles
        self._grid.scrolled.connect(self._on_grid_scrolled)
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
        self._zoom_slider.setAccessibleName("Size of the photos")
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
            "QPushButton { background-color: #C62828; color: white; "
            "font-size: 13px; font-weight: bold; padding: 6px 16px; "
            "border-radius: 4px; }"
            "QPushButton:hover { background-color: #B71C1C; }"
            "QPushButton:disabled { background-color: palette(mid); color: palette(window); }"
        )
        self._delete_now_btn.setEnabled(False)
        self._delete_now_btn.clicked.connect(self.delete_now_requested.emit)
        toolbar.addWidget(self._delete_now_btn)

        self._apply_btn = QPushButton("Apply Changes")
        self._apply_btn.setToolTip(
            "Move/keep/delete every decided photo. Shows a summary first — "
            "nothing happens until you confirm.")
        self._apply_btn.setStyleSheet(
            "QPushButton { background-color: #2E7D32; color: white; "
            "font-size: 13px; font-weight: bold; padding: 6px 16px; "
            "border-radius: 4px; }"
            "QPushButton:hover { background-color: #1B5E20; }"
        )
        self._apply_btn.clicked.connect(self.apply_requested.emit)
        toolbar.addWidget(self._apply_btn)

        layout.addLayout(toolbar)

        # ── Filter bar ──
        filter_bar = WrapLayout()

        filter_bar.addWidget(QLabel("Faces:"))
        self._face_filter = QComboBox()
        self._face_filter.setAccessibleName("Show by faces")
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
        self._expr_filter.setAccessibleName("Show by expression")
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
        self._quality_filter.setAccessibleName("Show by quality")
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
        self._dup_filter.setAccessibleName("Show by copies")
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
        theme.style_check(self._hide_singletons)
        self._hide_singletons.setChecked(True)
        self._hide_singletons.setToolTip(
            "Hide one-photo groups that are already set to Keep — there's "
            "nothing to decide on them. Untick to see every photo.")
        self._hide_singletons.toggled.connect(self._apply_filters)
        filter_bar.addWidget(self._hide_singletons)


        filter_bar.addWidget(QLabel("Event:"))
        self._event_filter = QComboBox()
        self._event_filter.setAccessibleName("Show an event")
        self._event_filter.addItem(EVENT_FILTER_ALL)
        self._event_filter.currentTextChanged.connect(self._apply_filters)
        self._event_filter.setMinimumWidth(200)
        filter_bar.addWidget(self._event_filter)


        # Filename search (FEAT-05).
        filter_bar.addWidget(QLabel("Search:"))
        self._search_box = QLineEdit()
        self._search_box.setAccessibleName("Search by file name")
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
        self._sort_combo.setAccessibleName("Sort by")
        self._sort_combo.addItems(SORT_OPTIONS)
        self._sort_combo.currentTextChanged.connect(self._on_sort_changed)
        filter_bar.addWidget(self._sort_combo)


        # View scope (O1): one group at a time, or the whole batch ranked.
        filter_bar.addWidget(QLabel("View:"))
        self._view_combo = QComboBox()
        self._view_combo.setAccessibleName("Groups or all photos")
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
        theme.style_text(self._thumb_status, theme.SMALL_PT, soft=True)
        filter_bar.addWidget(self._thumb_status)


        self._filter_status = QLabel("")
        theme.style_text(self._filter_status, theme.SMALL_PT, soft=True)
        filter_bar.addWidget(self._filter_status)

        layout.addLayout(filter_bar)

        # ── Splitter: cluster list | thumbnail grid ──
        splitter = QSplitter(Qt.Horizontal)

        # Left: Cluster list
        self._cluster_list = QListWidget()
        self._cluster_list.setAccessibleName("Groups of photos")
        self._cluster_list.setMinimumWidth(200)
        self._cluster_list.setMaximumWidth(280)
        self._cluster_list.currentRowChanged.connect(self._on_cluster_selected)
        splitter.addWidget(self._cluster_list)

        # Right: the photos
        self._wheel_zoom = _CtrlWheelZoom(
            lambda steps: self._zoom_in() if steps > 0 else self._zoom_out(), self)
        self._grid.viewport().installEventFilter(self._wheel_zoom)
        splitter.addWidget(self._grid)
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
            f"QPushButton:hover {{ background-color: #1B5E20; }}"
        )
        self._btn_keep_all.clicked.connect(self._keep_all)
        actions.addWidget(self._btn_keep_all)

        self._btn_archive_all = QPushButton("Set All Aside")
        self._btn_archive_all.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_ARCHIVE}; color: white; "
            f"padding: 4px 12px; border-radius: 3px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #8A3D00; }}"
        )
        self._btn_archive_all.clicked.connect(self._archive_all)
        actions.addWidget(self._btn_archive_all)

        self._btn_delete_all = QPushButton("Delete All")
        self._btn_delete_all.setStyleSheet(
            f"QPushButton {{ background-color: {COLOR_DELETE}; color: white; "
            f"padding: 4px 12px; border-radius: 3px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #B71C1C; }}"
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
            "QPushButton { background-color: #1F6FEB; color: white; "
            "padding: 4px 12px; border-radius: 3px; font-weight: bold; }"
            "QPushButton:hover { background-color: #1A5FCC; }"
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
        self._keep_label.setStyleSheet(f"color: {theme.verdict_ink(Verdict.KEEP)}; font-weight: bold;")
        status_row.addWidget(self._keep_label)

        status_row.addWidget(QLabel("|"))

        self._archive_label = QLabel("0 SET ASIDE")
        self._archive_label.setStyleSheet(f"color: {theme.verdict_ink(Verdict.ARCHIVE)}; font-weight: bold;")
        status_row.addWidget(self._archive_label)

        status_row.addWidget(QLabel("|"))

        self._delete_label = QLabel("0 DELETE")
        self._delete_label.setStyleSheet(f"color: {theme.verdict_ink(Verdict.DELETE)}; font-weight: bold;")
        status_row.addWidget(self._delete_label)

        status_row.addWidget(QLabel("|"))

        self._review_label = QLabel("0 REVIEW")
        self._review_label.setStyleSheet(f"color: {theme.verdict_ink(Verdict.REVIEW)}; font-weight: bold;")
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

    # ── Zoom helper methods ──────────────────────────────

    def _get_display_size(self) -> int:
        """Get current thumbnail display size from slider."""
        return self._current_display_size

    def _preview_step_for(self, display_size: int) -> int:
        """Preview step a tile of `display_size` points needs, or 0 when the
        cached thumbnail is already sharp enough on this screen."""
        needed = screen_pixels(self, display_size)
        return 0 if needed <= THUMB_CACHE_SIZE else preview_step(needed)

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
        self._hover_preview.mouse_gone()
        viewer = PhotoViewer(photos, index, on_verdict=self._viewer_set_verdict,
                             on_undo=self._viewer_undo, parent=self, reason_for=self._reason)
        viewer.exec()
        # Leave the grid where the user left the viewer.
        last = viewer.current_photo().id
        if self._grid.index_of(last) >= 0:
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

        for widget in self._thumb_widgets.values():
            widget.update_size(value)
        self._grid.resize_tiles(card_size(value))

        # Sharper pictures are asked for once, after dragging pauses.
        self._zoom_debounce.start()

    def _apply_zoom_change(self):
        """Load sharp pictures for the size the slider came to rest on."""
        self._request_previews()

    def _apply_zoom_change_immediately(self):
        """Commit the final slider position when the handle is released."""
        self._zoom_debounce.stop()
        self._apply_zoom_change()

    def _show_photos(self, photos: list[Photo]):
        """Fill the grid with these photos, from the top."""
        self._current_photos = photos
        self._photo_of = {p.id: p for p in photos}
        # "Best in group" cue, only when there is a genuine choice. Same ordering
        # the verdict ranking uses, so 'Best' marks the photo kept first.
        self._best_photo_id = min(
            photos, key=best_first).id if len(photos) > 1 else None
        self._grid.show_tiles(list(self._photo_of), card_size(self._current_display_size))
        self._request_previews()

    def _make_tile(self, photo_id: str) -> ThumbnailWidget:
        """Build the card of one photo; the grid asks for it when it comes near the screen."""
        photo = self._photo_of[photo_id]
        widget = ThumbnailWidget(photo, is_best=(photo_id == self._best_photo_id),
                                 suggestion=self._suggestions.get(photo_id))
        pixmap = self._preview_pixmaps.get(photo_id)
        if pixmap is not None:
            self._preview_pixmaps.move_to_end(photo_id)
        elif photo.thumb_path and os.path.isfile(photo.thumb_path):
            pixmap = self._thumb_pixmap(photo.thumb_path)
        widget.set_pixmap(pixmap or QPixmap(), self._current_display_size)
        widget.set_selected(photo_id in self._selected_ids)

        widget.clicked.connect(self._on_photo_clicked)
        widget.verdict_changed.connect(self._on_thumb_verdict_changed)
        widget.hovered.connect(self._mouse_over)
        widget.open_requested.connect(self._open_viewer)
        widget.unhovered.connect(self._hover_preview.mouse_gone)
        return widget

    def _on_grid_scrolled(self):
        self._hover_preview.mouse_gone()
        self._preview_timer.start()

    def _request_previews(self):
        """Ask for sharp pictures where the stored thumbnail is too small:
        first for the photos on screen, then for the row around them."""
        step = self._preview_step_for(self._current_display_size)
        if step != self._preview_pixmap_size:
            self._preview_pixmaps.clear()
            self._preview_pixmap_size = step
        if not step:
            return
        nearby = dict.fromkeys(self._grid.on_screen() + list(self._thumb_widgets))
        missing = [self._photo_of[i] for i in nearby if i not in self._preview_pixmaps]
        if missing:
            self.previews_requested.emit(missing, step)

    @Slot(str, int, object)
    def on_preview_ready(self, photo_id: str, step: int, image):
        """Swap in a worker-decoded preview if it still matches the view."""
        if step != self._preview_step_for(self._current_display_size):
            return
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            return
        self._preview_pixmap_size = step
        self._preview_pixmaps[photo_id] = pixmap
        self._preview_pixmaps.move_to_end(photo_id)
        used = sum(p.width() * p.height() * 4 for p in self._preview_pixmaps.values())
        while used > PREVIEW_MEMORY and len(self._preview_pixmaps) > 1:
            _, old = self._preview_pixmaps.popitem(last=False)
            used -= old.width() * old.height() * 4
        widget = self._thumb_widgets.get(photo_id)
        if widget:
            widget.set_pixmap(pixmap, self._current_display_size)

    def _mouse_over(self, photo_id: str):
        photo, tile = self._photo_of.get(photo_id), self._thumb_widgets.get(photo_id)
        if photo and tile:
            self._hover_preview.mouse_over(photo, tile.picture())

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
        self._show_photos([])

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
        self._show_photos(ordered)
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
        This is what the whole-batch actions work on."""
        photos = self._all_photos()
        if self._passing_photo_ids is not None:
            photos = [p for p in photos if p.id in self._passing_photo_ids]
        return photos

    def _show_all_photos_ranked(self):
        """Lay every filtered photo out in one quality order (O1)."""
        ordered = sort_photos(self._filtered_photos(),
                              self._sort_combo.currentText())
        self._current_cluster_idx = -1
        self._show_photos(ordered)
        if ordered:
            self._select_photo(ordered[0].id)
        self._cluster_pos_label.setText(
            f"All {len(ordered):,} photos (ranked)" if ordered else self._empty_state_message())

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
        self._selected_ids = {photo_id} if self._grid.index_of(photo_id) >= 0 else set()
        self._apply_selection_visuals()
        self._ensure_selected_visible()

    def _ensure_selected_visible(self):
        """Scroll the grid so the selected photo is on screen — otherwise
        arrow-key navigation moves an unseen selection and looks broken."""
        self._grid.ensure_visible(self._selected_photo_id)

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
                "font-size: 12px; font-weight: bold;")
        else:
            self._selection_count_label.setText(
                "Ctrl+click selects several photos to decide together. Press ? for all shortcuts.")
            theme.style_text(self._selection_count_label, theme.SMALL_PT, soft=True)

    def _clear_selection(self):
        self._selected_ids = set()
        self._selected_photo_id = None
        self._apply_selection_visuals()

    def _select_all_shown(self):
        """Select every photo in the grid, also those further down."""
        self._selected_ids = set(self._photo_of)
        self._selected_photo_id = next(iter(self._selected_ids), None)
        self._apply_selection_visuals()

    def _get_current_photos(self) -> list[Photo]:
        # The displayed (sorted) order, so keyboard navigation matches the grid.
        return self._current_photos

    def _selected_photo_index(self) -> int:
        return self._grid.index_of(self._selected_photo_id)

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
            self._decide(self._selected_ids, verdict)
        elif photo_id in self._photo_of:
            self._photo_of[photo_id].user_override = True
        self._update_global_counts()
        self._update_cluster_list_item()
        self.review_state_changed.emit()

    def _decide(self, photo_ids: set[str], verdict: Verdict) -> bool:
        """Give these photos of the grid a verdict, on screen or not."""
        photos = [self._photo_of[i] for i in photo_ids if i in self._photo_of]
        for photo in photos:
            photo.user_override = True
            photo.verdict = verdict
            widget = self._thumb_widgets.get(photo.id)
            if widget:
                widget.update_verdict(verdict)
        return bool(photos)

    def _set_selected_verdict(self, verdict: Verdict):
        # Apply to every selected photo (FEAT-03), or the anchor as a fallback.
        target_ids = self._selected_ids or (
            {self._selected_photo_id} if self._selected_photo_id else set())
        if self._decide(target_ids, verdict):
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
            ranked = sorted(members, key=best_first)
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
        target = idx + direction * self._grid.columns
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
