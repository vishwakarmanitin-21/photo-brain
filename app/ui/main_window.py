"""Main window with stacked navigation: Setup -> Scan -> Final check (-> Detailed review)."""
import os
import uuid
import logging

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QStackedWidget, QVBoxLayout, QMessageBox, QDialog,
    QApplication,
)
from PySide6.QtCore import QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices

from app.util.app_settings import AppSettings

from app.ui.setup_view import SetupView
from app.ui.scan_view import ScanView
from app.ui.review_view import ReviewView
from app.ui.final_check_view import FinalCheckView
from app.ui.copy_dialog import CopyDialog
from app.ui.dialogs import (
    SettingsDialog, ApplyConfirmDialog, FreeSpaceDialog, UndoResultDialog, _format_bytes,
    run_with_progress,
)
from app.ui.people_dialog import PeopleDialog
from app.core.arrange import Arrange, subfolders
from app.core.auto_shortlist import Amount
from app.core.copy_out import CopyResult, copy_groups
from app.core.faces import can_match_faces
from app.core.family import FolderPeople
from app.core.findings import Notes
from app.core.known_people import KnownPeople
from app.core.scanner import read_missing_prints
from app.core.session_store import SessionStore
from app.core.models import DEFAULT_PHASH_THRESHOLD, SessionStatus, Verdict
from app.core.thumbnails import (
    PreviewCache, ThumbnailCache, valid_keys as thumbnail_valid_keys,
)
from app.core.file_ops import FileOperator, find_last_copy_deletions
from app.workers.scan_worker import ScanWorker
from app.workers.task_worker import TaskStopped
from app.workers.thumb_worker import ThumbWorker
from app.workers.preview_worker import PreviewWorker
from app.util.paths import (
    KEEP_FOLDER, SET_ASIDE_FOLDER, get_db_path, get_thumb_dir, get_preview_dir, get_log_dir, extended_path,
)
from app.util.logging_util import setup_logging
from app.util.recycle_bin import recycle_bin_room

log = logging.getLogger("photobrain.main_window")


# ── Review autosave: write only what changed (PERF-11) ───────────────
# Every decision used to re-save every photo and group in the library (the
# UX audit measured ~200 ms per save on 5,000 photos vs ~1 ms for one).

def _photo_review_state(p):
    """The fields review can change on a photo (plus where it lives)."""
    return (p.verdict, p.user_override, p.thumb_path, p.filepath, p.cluster_id)


def _cluster_review_state(c):
    return (c.keep_count, c.delete_count, c.reviewed)


def _changed(items, state_of, snapshot):
    """Items whose state differs from the last saved snapshot — all of them
    when there is no snapshot (nothing known about the database yet)."""
    if snapshot is None:
        return list(items)
    return [i for i in items if snapshot.get(i.id) != state_of(i)]

VIEW_SETUP = 0
VIEW_SCAN = 1
VIEW_REVIEW = 2
VIEW_CHECK = 3


def _friendly_error(exc: Exception) -> str:
    """Translate low-level OS errors into plain guidance instead of dumping
    raw 'WinError 32' text at the user (UX-10). The technical detail still
    goes to the log via the caller's log.exception()."""
    if isinstance(exc, PermissionError):
        return ("PhotoBrain couldn't access one of your files — it may be open "
                "in another program (a photo viewer, backup tool, or Explorer "
                "preview). Close anything using the folder and try again.")
    if isinstance(exc, FileNotFoundError):
        return ("A file or folder couldn't be found — it may have been moved or "
                "renamed outside PhotoBrain since the scan. Re-scan the folder "
                "and try again.")
    if isinstance(exc, OSError) and getattr(exc, "winerror", None):
        return ("Windows reported a problem while moving your photos. Nothing "
                "was deleted. The technical details were saved to the log.")
    text = str(exc).strip()
    return text or "An unexpected error occurred. See the log for details."


def _arrange_named(value: str) -> Arrange:
    """The arrangement saved in the settings, or all together."""
    try:
        return Arrange(value)
    except ValueError:
        return Arrange.TOGETHER


def _verdict_bytes(photos) -> tuple[int, int, int]:
    """Total file sizes (keep, archive, delete) for the apply summary."""
    keep = archive = delete = 0
    for p in photos:
        size = p.file_size or 0
        if p.verdict == Verdict.KEEP:
            keep += size
        elif p.verdict == Verdict.ARCHIVE:
            archive += size
        elif p.verdict == Verdict.DELETE:
            delete += size
    return keep, archive, delete


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.store: SessionStore | None = None
        self.session_id: str = ""
        self.source_folder: str = ""
        self.scan_worker: ScanWorker | None = None
        self.thumb_worker: ThumbWorker | None = None
        self.thumb_cache: ThumbnailCache | None = None
        self.preview_cache: PreviewCache | None = None
        self.preview_workers: set[PreviewWorker] = set()
        self._known_people = KnownPeople()
        self._folder_people: FolderPeople | None = None     # of the open folder, once asked for
        self._count_before = 0      # how many photos to keep, chosen before a new scan

        # Settings defaults — seeded from saved preferences so choices persist
        # across launches (UX-13).
        self._settings = AppSettings()
        self._phash_threshold = self._settings.threshold(DEFAULT_PHASH_THRESHOLD)
        self._keep_per_cluster = self._settings.keep_per_cluster(2)
        self._event_gap_hours = self._settings.event_gap_hours(4.0)
        self._face_detection_enabled = self._settings.face_detection(True)
        self._face_min_confidence = self._settings.face_min_confidence(0.5)

        self._review_save_timer = QTimer(self)
        self._review_save_timer.setSingleShot(True)
        self._review_save_timer.setInterval(400)
        self._review_save_timer.timeout.connect(self._persist_review_state)

        self._build_ui()
        self._connect_signals()
        self._restore_geometry()

    def _restore_geometry(self):
        geo = self._settings.geometry()
        if geo is not None:
            try:
                if self.restoreGeometry(geo):
                    return
            except Exception:
                log.exception("Failed to restore window geometry")
        self.resize(1200, 800)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)

        self.stack = QStackedWidget()
        self.setup_view = SetupView()
        self.scan_view = ScanView()
        self.review_view = ReviewView()
        self.final_check_view = FinalCheckView()
        # The screen whose decisions count right now (saved, applied, undone).
        self._decision_view = self.review_view

        # Apply saved review preferences (UX-13).
        self.review_view.set_hide_singletons(self._settings.hide_singletons(True))
        self.review_view.set_zoom(self._settings.zoom(self.review_view.current_zoom()))

        self.setup_view.set_with_videos(self._settings.with_videos())
        self.setup_view.offer_last_folder(self._settings.last_folder())
        self.stack.addWidget(self.setup_view)   # 0
        self.stack.addWidget(self.scan_view)    # 1
        self.stack.addWidget(self.review_view)  # 2
        self.stack.addWidget(self.final_check_view)  # 3

        layout.addWidget(self.stack)

    def _connect_signals(self):
        self.setup_view.scan_requested.connect(self._start_scan)
        self.setup_view.resume_requested.connect(self._resume_session)
        self.setup_view.settings_requested.connect(self._show_settings)
        self.setup_view.with_videos_changed.connect(self._settings.save_with_videos)
        self.scan_view.cancel_requested.connect(self._cancel_scan)
        self.scan_view.continue_requested.connect(self._on_continue_to_review)
        self.review_view.apply_requested.connect(self._on_apply)
        self.review_view.delete_now_requested.connect(self._on_delete_now)
        self.review_view.apply_cluster_requested.connect(self._on_apply_cluster)
        self.review_view.undo_requested.connect(self._on_undo)
        self.review_view.back_requested.connect(self._back_to_final_check)
        self.review_view.open_log_requested.connect(self._open_log_folder)
        self.review_view.review_state_changed.connect(self._schedule_review_save)
        self.review_view.previews_requested.connect(self._start_preview_worker)
        self.final_check_view.apply_requested.connect(self._on_apply)
        self.final_check_view.undo_requested.connect(self._on_undo)
        self.final_check_view.home_requested.connect(self._go_home)
        self.final_check_view.details_requested.connect(self._open_detailed_review)
        self.final_check_view.open_kept_requested.connect(self._open_kept_folder)
        self.final_check_view.copy_requested.connect(self._copy_photos)
        self.final_check_view.free_space_requested.connect(self._free_space)
        self.final_check_view.review_state_changed.connect(self._schedule_review_save)
        self.final_check_view.set_zoom(self._settings.check_zoom())
        self.final_check_view.zoom_changed.connect(self._settings.save_check_zoom)
        self.final_check_view.amount_changed.connect(self._settings.save_amount)
        self.final_check_view.count_changed.connect(lambda n: self._settings.save_count(self.session_id, n))
        self.final_check_view.family_requested.connect(self._choose_family)
        self.final_check_view.only_family_requested.connect(self._show_only_family)

    # ── Navigation ───────────────────────────────────────

    def _navigate(self, index: int):
        self.stack.setCurrentIndex(index)

    def _go_home(self):
        self._save_decisions_now()
        self._navigate(VIEW_SETUP)
        self.setup_view.refresh_session()

    def _save_decisions_now(self):
        """Write waiting decisions before another screen reads them back."""
        if self._review_save_timer.isActive():
            self._review_save_timer.stop()
            self._persist_review_state()

    @Slot()
    def _open_detailed_review(self):
        self._save_decisions_now()
        self._show_safely(self._load_review)

    @Slot()
    def _back_to_final_check(self):
        self._save_decisions_now()
        self._show_safely(self._load_final_check)

    def _show_safely(self, load):
        try:
            load()
        except Exception as e:
            log.exception("Failed to load the photos")
            QMessageBox.critical(self, "Couldn't Open Your Photos", _friendly_error(e))

    # ── Scan ─────────────────────────────────────────────

    @Slot(str)
    def _start_scan(self, folder: str):
        self.source_folder = folder
        self._folder_people = None
        setup_logging(get_log_dir(folder))

        # A worker from a previous scan may still hold a connection to the
        # old store; closing it underneath the worker corrupts mid-writes.
        if not self._ensure_scan_worker_stopped():
            QMessageBox.information(
                self, "Previous Scan Still Stopping",
                "The previous scan is still shutting down.\n"
                "Please try again in a few seconds.",
            )
            return

        # Open/create session store
        db_path = get_db_path(folder)
        if self.store:
            self.store.close()
        self.store = SessionStore(db_path)

        # The scan before stays until the new one is complete, and the user's decisions
        # are carried over. Only what was sorted can't be put back after that.
        existing = self._last_complete_session()
        self._count_before = self._settings.count(existing.id) if existing else 0
        if existing and self.store.get_apply_log(existing.id):
            reply = QMessageBox.warning(
                self,
                "Look Through This Folder Again?",
                "You sorted photos in this folder before. They stay where they are, but after "
                "looking through the folder again PhotoBrain can no longer put them back.\n\n"
                "Your other decisions are kept. Continue?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        self.session_id = uuid.uuid4().hex[:12]
        self.store.create_session(
            self.session_id, folder,
            self._phash_threshold, self._keep_per_cluster,
            self._event_gap_hours, self._face_detection_enabled,
        )

        self.thumb_cache = ThumbnailCache(get_thumb_dir(folder))
        self.preview_cache = PreviewCache(get_preview_dir(folder))

        self.scan_view.reset(with_faces=self._face_detection_enabled)
        self._navigate(VIEW_SCAN)
        self.scan_view.start_timer()

        self.scan_worker = ScanWorker(
            folder, self.store, self.session_id,
            self._phash_threshold, self._keep_per_cluster,
            self._event_gap_hours, self._face_detection_enabled,
            face_min_confidence=self._face_min_confidence,
            face_prints=self._remember_folder_for_faces(folder),
            with_videos=self.setup_view.with_videos(),
        )
        self.scan_worker.progress_updated.connect(self.scan_view.update_progress)
        self.scan_worker.current_file.connect(self.scan_view.update_current_file)
        self.scan_worker.stats_updated.connect(self.scan_view.update_stats)
        self.scan_worker.phase_changed.connect(self.scan_view.update_phase)
        self.scan_worker.scan_finished.connect(self._on_scan_finished)
        self.scan_worker.scan_error.connect(self._on_scan_error)
        self.scan_worker.start()

    def _last_complete_session(self):
        """The last scan of this folder that was completed. What a scan left behind that
        never got that far (after a power cut, say) is cleared away: it holds no decisions."""
        while (session := self.store.get_session()) and session.status in (SessionStatus.NEW, SessionStatus.SCANNING):
            log.info("Clearing the unfinished session %s", session.id)
            self.store.delete_session_data(session.id)
        return session

    def _ensure_scan_worker_stopped(self, timeout_ms: int = 10000) -> bool:
        """Cancel a running scan worker and wait for it to exit.

        Returns True when no scan worker is running afterwards. Callers must
        not close or replace the session store while this returns False —
        the worker thread still holds a live SQLite connection.
        """
        if not (self.scan_worker and self.scan_worker.isRunning()):
            return True
        self.scan_worker.cancel()
        return self.scan_worker.wait(timeout_ms)

    @Slot()
    def _cancel_scan(self):
        # Paint "Cancelling…" immediately so the click is acknowledged before
        # we block waiting for the worker's in-flight batch to unwind.
        self.scan_view.show_cancelling()
        QApplication.processEvents()
        self._ensure_scan_worker_stopped(5000)
        self.scan_view.stop_timer()
        self._navigate(VIEW_SETUP)

    @Slot()
    def _on_scan_finished(self):
        self.scan_view.stop_timer()
        self.scan_view.show_completed()
        log.info("Scan finished — showing the final check")
        if self._count_before:
            self._settings.save_count(self.session_id, self._count_before)
        self.final_check_view.reset()
        self._show_safely(self._load_final_check)
        if not self.scan_worker.can_read_faces:
            QMessageBox.warning(
                self, "Faces were not checked",
                "PhotoBrain couldn't look for faces, so it chose by focus and light only. "
                "Closed eyes and your family were not considered.\n\n"
                "Installing PhotoBrain again usually fixes this.")

    @Slot()
    def _on_continue_to_review(self):
        self._show_safely(self._load_final_check)

    @Slot(str)
    def _on_scan_error(self, msg: str):
        self.scan_view.stop_timer()
        QMessageBox.warning(self, "Scan Error", msg)
        self._navigate(VIEW_SETUP)

    # ── Resume ───────────────────────────────────────────

    @Slot(str)
    def _resume_session(self, folder: str):
        self.source_folder = folder
        self._folder_people = None
        setup_logging(get_log_dir(folder))

        db_path = get_db_path(folder)
        if self.store:
            self.store.close()
        self.store = SessionStore(db_path)
        self.thumb_cache = ThumbnailCache(get_thumb_dir(folder))
        self.preview_cache = PreviewCache(get_preview_dir(folder))

        session = self._last_complete_session()
        if not session:
            QMessageBox.information(self, "Not Looked Through Yet",
                                    "PhotoBrain has not finished looking through this folder. Please start a scan.")
            return

        self.session_id = session.id
        self._phash_threshold = session.phash_threshold
        self._keep_per_cluster = session.keep_per_cluster
        self._event_gap_hours = session.event_gap_hours
        self._face_detection_enabled = session.face_detection_enabled

        self.final_check_view.reset()
        self._show_safely(self._load_final_check)

    # ── Final check ──────────────────────────────────────

    def _load_final_check(self):
        """Show the app's decision for every photo, ready for the user's last look."""
        if not self.store:
            return
        self.store.update_session_status(self.session_id, SessionStatus.REVIEWING)
        clusters = self.store.get_clusters_by_session(self.session_id)
        photos = self.store.get_photos_by_session(self.session_id)
        self._prune_caches(photos)
        self._remember_saved(photos, clusters)
        try:
            amount = Amount(self._settings.amount(Amount.BALANCED.value))
        except ValueError:
            amount = Amount.BALANCED
        self._settings.save_last_folder(self.source_folder)
        self._decision_view = self.final_check_view
        family = self._family_photos(photos)
        # People were looked for only if the user keeps just their family's photos.
        self.final_check_view.offer_family(
            can_match_faces() and any(p.faces for p in photos),
            nobody_recognised=family is None and self._settings.only_family() and self._folder_people is not None)
        self.final_check_view.load(
            photos, clusters, amount, can_undo=bool(self.store.get_apply_log(self.session_id)),
            family=family, people=self._named_faces(), count=self._settings.count(self.session_id))
        self._schedule_review_save()    # the suggestions, so the detailed review shows them too
        self._load_thumbnails(photos, self.final_check_view.shown_photos())
        self._navigate(VIEW_CHECK)

    # ── My family (FEAT-08) ──────────────────────────────

    def _remember_folder_for_faces(self, folder: str) -> bool:
        """Whether a scan should describe faces: only once the user has a family here."""
        if not (self._face_detection_enabled and can_match_faces() and self._known_people.has_family()):
            return False
        self._known_people.remember_folder(folder)
        return True

    def _find_people(self, photos) -> FolderPeople:
        """Group the folder's faces into people; the first time this reads the photos."""
        if self._folder_people is None:
            store, session_id = self.store, self.session_id
            self._known_people.remember_folder(self.source_folder)

            def find(report):
                prints = store.get_face_prints(session_id)
                missing = read_missing_prints(photos, prints, report)
                store.save_face_prints(session_id, missing)
                store.save_notes(Notes({}, {}, {p.sha256: missing[p.id] for p in photos if p.sha256 and missing.get(p.id)}))
                return FolderPeople(photos, {**prints, **missing}, self._known_people.everyone())

            self._folder_people = run_with_progress(self, "Finding the people in your photos…", find)
        return self._folder_people

    def _named_faces(self):
        """Whose faces are whose, if this folder's people were looked for."""
        people = self._folder_people
        self.final_check_view.tell_apart(people.numbered_faces() if people is not None else {})
        return people.named_faces() if people is not None else {}

    def _family_photos(self, photos):
        """The photos to keep if only family counts, or None for everyone's."""
        if not (self._settings.only_family() and can_match_faces() and self._known_people.has_family()
                and any(p.faces for p in photos)):
            return None
        people = self._find_people(photos)
        # Nobody recognised: setting the whole folder aside would help no one.
        return people.matches(people.family()) or None

    @Slot()
    def _choose_family(self):
        self._show_safely(self._ask_for_family)

    def _ask_for_family(self):
        photos = self.final_check_view.get_all_photos()
        people = self._find_people(photos)
        if not people.people:
            QMessageBox.information(
                self, "No Faces to Choose From",
                "PhotoBrain found no faces clear enough to tell people apart in this folder.")
            return
        dialog = PeopleDialog(people, photos, self)
        dialog.forget_requested.connect(self._forget_faces)
        if dialog.exec() != QDialog.Accepted:
            return
        self._known_people.save(*people.learn(
            dialog.chosen(), dialog.names(), dialog.renamed(), dialog.strangers()))
        people.use(self._known_people.everyone())
        self._settings.save_only_family(True)
        self.final_check_view.set_family(people.matches(dialog.chosen()), self._named_faces())

    @Slot(bool)
    def _show_only_family(self, only_family: bool):
        if only_family:
            self._show_safely(self._switch_to_family)
        else:
            self._settings.save_only_family(False)
            self.final_check_view.set_family(None, self._named_faces())

    def _switch_to_family(self):
        people = self._find_people(self.final_check_view.get_all_photos())
        if not people.family():
            self._ask_for_family()      # nobody known yet, or nobody recognised here
            return
        self._settings.save_only_family(True)
        self.final_check_view.set_family(people.matches(people.family()), self._named_faces())

    @Slot()
    def _forget_faces(self):
        unreached = self._known_people.forget_everything()
        self._folder_people = None
        self._settings.save_only_family(False)
        self.final_check_view.set_family(None, self._named_faces())
        text = "PhotoBrain no longer knows any faces."
        if unreached:
            text = ("Everything on this PC is erased except in these folders, which can't be reached now "
                    "(is a drive unplugged?). Connect them and choose Forget everyone again:\n\n"
                    + "\n".join(unreached))
        QMessageBox.information(self, "Faces Forgotten", text)

    def _remember_saved(self, photos, clusters):
        """What the database holds right now — saves then write only the
        differences (PERF-11)."""
        self._persisted_photos = {p.id: _photo_review_state(p) for p in photos}
        self._persisted_clusters = {c.id: _cluster_review_state(c) for c in clusters}

    def _load_thumbnails(self, photos, on_screen):
        """Thumbnails in the background — the photos on screen first (PERF-08)."""
        shown = {p.id: place for place, p in enumerate(on_screen)}
        self._start_thumb_worker(sorted(photos, key=lambda p: shown.get(p.id, len(shown))))

    def _reload_decisions(self):
        """Refresh the screen in use after files were moved or put back."""
        if self._decision_view is self.final_check_view:
            self._load_final_check()
        else:
            self._load_review(preserve_place=True)

    @Slot()
    def _open_kept_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.join(self.source_folder, KEEP_FOLDER)))

    # ── Copying to another folder ────────────────────────

    @Slot()
    def _copy_photos(self):
        view = self.final_check_view
        photos = view.get_all_photos()
        dialog = CopyDialog(photos, view.suggestions(), view.only_family(), self.source_folder,
                            _arrange_named(self._settings.copy_arrange("")), self._settings.copy_target(), self)
        if dialog.exec() != QDialog.Accepted:
            return
        groups, arrange, target = dialog.groups(), dialog.arrange(), dialog.target()
        self._settings.save_copying(arrange.value, target)
        try:
            result = run_with_progress(self, "Copying your photos…", lambda report: copy_groups(
                groups, subfolders(photos, arrange, self.source_folder), target, photos, report), can_stop=True)
        except TaskStopped:
            QMessageBox.information(self, "Copying Stopped",
                                    "The photos copied so far are in the folder. Copy again to go on: "
                                    "those that are there already are not copied twice.")
            return
        except Exception as e:
            log.exception("Copying failed")
            QMessageBox.critical(self, "Couldn't Copy", _friendly_error(e))
            return
        self._show_copied(result, target)

    def _show_copied(self, result: CopyResult, target: str):
        text = f"{result.copied:,} photos were copied to\n{target}"
        if result.there_already:
            text += f"\n\n{result.there_already:,} were there already."
        if result.failed:
            text += f"\n\n{result.failed:,} could not be copied. They may be open in another program or no longer there."
        box = QMessageBox(QMessageBox.Warning if result.failed else QMessageBox.Information, "Photos Copied", text,
                          QMessageBox.Close, self)
        show = box.addButton("Open the folder", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is show:
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    # ── Freeing space ────────────────────────────────────

    @Slot()
    def _free_space(self):
        """Move the set-aside photos to the Recycle Bin, once the user has said so."""
        operator = FileOperator(self.source_folder, self.store, self.session_id)
        entries = operator.set_aside_entries()
        if not entries:
            QMessageBox.information(self, "Nothing to Free", "The set-aside photos are no longer in their folder.")
            return
        size = sum(os.path.getsize(extended_path(e.destination_path)) for e in entries)
        folder = os.path.join(self.source_folder, SET_ASIDE_FOLDER)
        if not os.path.isdir(folder):
            folder = os.path.dirname(entries[0].destination_path)
        dialog = FreeSpaceDialog(sum(bool(e.photo_id) for e in entries), size,
                                 lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
                                 recycle_bin_room(self.source_folder), self)
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            moved, failed = run_with_progress(self, "Moving photos to the Recycle Bin…", operator.recycle_set_aside)
        except Exception as e:
            log.exception("Freeing space failed")
            QMessageBox.critical(self, "Couldn't Free the Space", _friendly_error(e))
            return
        self._reload_decisions()
        text = f"{moved:,} photos are in the Recycle Bin. Empty it to get the space back."
        if failed:
            text += f"\n\n{failed:,} stayed where they are. They may be open in another program."
        QMessageBox.information(self, "Space Freed", text)

    # ── Detailed review ──────────────────────────────────

    def _load_review(self, preserve_place: bool = False):
        if not self.store:
            return
        prev_state = (
            self.review_view.get_view_state() if preserve_place else None
        )
        self.store.update_session_status(self.session_id, SessionStatus.REVIEWING)

        clusters = self.store.get_clusters_by_session(self.session_id)
        by_cluster = self.store.get_photos_grouped_by_cluster(self.session_id)
        cluster_photos = {c.id: by_cluster.get(c.id, []) for c in clusters}

        # Load events
        events = self.store.get_events_by_session(self.session_id)

        # Check if undo is available
        apply_log = self.store.get_apply_log(self.session_id)
        has_undo = len(apply_log) > 0

        all_photos = []
        for photos in cluster_photos.values():
            all_photos.extend(photos)
        # Prune BEFORE the grid is built: cache files in an outdated format
        # (e.g. the sideways pre-UX-16 thumbnails) must be gone before tiles
        # load from photo.thumb_path, or they would flash up first.
        self._prune_caches(all_photos)

        self.review_view.load_data(clusters, cluster_photos, has_undo, events=events,
                                   suggestions=self.final_check_view.suggestions())
        if prev_state:
            self.review_view.apply_view_state(prev_state)
        self._decision_view = self.review_view
        self._remember_saved(all_photos, clusters)
        self._load_thumbnails(all_photos, self.review_view.shown_photos())

        self._navigate(VIEW_REVIEW)

    def _prune_caches(self, photos):
        """Drop cache files not belonging to the current library, so the
        thumbnail/preview caches stay bounded across rescans."""
        keep = thumbnail_valid_keys(photos)
        try:
            if self.thumb_cache:
                self.thumb_cache.prune(keep)
            if self.preview_cache:
                self.preview_cache.prune(keep)
        except Exception:
            log.exception("Cache prune failed")

    def _start_thumb_worker(self, photos):
        if not self.thumb_cache:
            return
        # Stop any previous thumbnail run before replacing it, so an old
        # QThread isn't left running unowned (crash risk) with a stale
        # thumb_ready connection into the review view.
        if self.thumb_worker and self.thumb_worker.isRunning():
            self.thumb_worker.cancel()
            self.thumb_worker.wait(2000)
        self.thumb_worker = ThumbWorker(photos, self.thumb_cache)
        self.thumb_worker.thumb_ready.connect(self.review_view.on_thumb_ready)
        self.thumb_worker.thumb_ready.connect(self.final_check_view.on_thumb_ready)
        self.thumb_worker.progress_updated.connect(self.review_view.set_thumb_progress)
        self.thumb_worker.start()

    @Slot(object, int)
    def _start_preview_worker(self, photos, display_size: int):
        """Decode and resize requested originals outside the UI thread."""
        if not self.preview_cache or not photos:
            return
        for worker in list(self.preview_workers):
            if worker.isRunning():
                worker.cancel()

        worker = PreviewWorker(photos, display_size, self.preview_cache)
        self.preview_workers.add(worker)
        worker.preview_ready.connect(self.review_view.on_preview_ready)
        worker.finished.connect(
            lambda current=worker: self.preview_workers.discard(current)
        )
        worker.start()

    @Slot()
    def _schedule_review_save(self):
        """Debounce frequent verdict changes into one SQLite write."""
        if self.store and self.session_id:
            self._review_save_timer.start()

    @Slot()
    def _persist_review_state(self):
        """Flush verdicts and cluster review markers to SQLite."""
        if not self.store or not self.session_id:
            return
        view = getattr(self, "_decision_view", None) or self.review_view
        photos = _changed(view.get_all_photos(), _photo_review_state,
                          getattr(self, "_persisted_photos", None))
        if photos:
            self.store.update_photos_batch(photos)
            if getattr(self, "_persisted_photos", None) is not None:
                self._persisted_photos.update({p.id: _photo_review_state(p) for p in photos})
        clusters = _changed(view.get_all_clusters(), _cluster_review_state,
                            getattr(self, "_persisted_clusters", None))
        if clusters:
            self.store.update_clusters_review_state(clusters)
            if getattr(self, "_persisted_clusters", None) is not None:
                self._persisted_clusters.update({c.id: _cluster_review_state(c) for c in clusters})

    # ── Apply ────────────────────────────────────────────

    @Slot()
    def _on_apply(self):
        if not self.store:
            return

        # Persist all verdicts on screen to SQLite
        all_photos = self._decision_view.get_all_photos()
        if all_photos:
            self.store.update_photos_batch(all_photos)

        # Get all clusters and filter out already-applied ones
        all_clusters = self.store.get_clusters_by_session(self.session_id)
        applied_cluster_ids = {c.id for c in all_clusters if c.applied}

        # Get photos from unapplied clusters only
        all_session_photos = self.store.get_photos_by_session(self.session_id)
        photos = [p for p in all_session_photos if p.cluster_id not in applied_cluster_ids]

        keep_count = sum(1 for p in photos if p.verdict == Verdict.KEEP)
        archive_count = sum(1 for p in photos if p.verdict == Verdict.ARCHIVE)
        delete_count = sum(1 for p in photos if p.verdict == Verdict.DELETE)
        review_count = sum(1 for p in photos if p.verdict == Verdict.REVIEW)

        if archive_count == 0 and delete_count == 0 and keep_count == 0:
            if applied_cluster_ids:
                QMessageBox.information(
                    self, "Nothing to Apply",
                    "All remaining clusters have either been applied or have no KEEP/ARCHIVE/DELETE verdicts.",
                )
            else:
                QMessageBox.information(
                    self, "Nothing to Apply",
                    "No photos have been marked as KEEP, ARCHIVE, or DELETE.",
                )
            return

        kb, ab, db = _verdict_bytes(photos)
        dialog = ApplyConfirmDialog(
            keep_count, archive_count, delete_count, review_count, self,
            last_copy_delete_count=len(find_last_copy_deletions(photos)),
            keep_bytes=kb, archive_bytes=ab, delete_bytes=db,
            not_photos=sum(p.verdict == Verdict.ARCHIVE and p.clutter > 0 for p in photos),
            noun="file" if any(p.is_video for p in photos) else "photo",
            arrange=_arrange_named(self._settings.sort_arrange("")), source_folder=self.source_folder,
        )
        if dialog.exec() != QDialog.Accepted:
            return
        self._settings.save_sort_arrange(dialog.arrange().value)
        places = subfolders(all_session_photos, dialog.arrange(), self.source_folder)

        # Execute apply for unapplied clusters
        try:
            operator = FileOperator(self.source_folder, self.store, self.session_id)
            processed, errors = run_with_progress(
                self, "Sorting your photos…", lambda report: operator.apply_verdicts(photos, report, places))

            # Only clusters that actually completed file operations should be
            # hidden from future applies. REVIEW-only and failed clusters stay.
            for cluster_id in operator.applied_cluster_ids:
                self.store.update_cluster_applied(cluster_id, True)

            self.store.update_session_status(self.session_id, SessionStatus.APPLIED)

            # Reload with undo available, keeping the user's place. The final
            # check then says itself that everything is sorted.
            self._reload_decisions()
            if errors:
                QMessageBox.warning(
                    self, "Some Photos Were Not Moved",
                    f"{processed:,} photos were sorted, but {errors:,} could not be moved and are "
                    "where they were. A file may be open in another program. Close it and sort again.")
            elif self._decision_view is self.review_view:
                QMessageBox.information(self, "Photos Sorted", f"{processed:,} photos were sorted.")

        except Exception as e:
            log.exception("Apply failed")
            QMessageBox.critical(self, "Apply Failed", _friendly_error(e))

    @Slot()
    def _on_delete_now(self):
        """Interim step: recycle only the DELETE-marked photos now, leaving
        Keep/Archive decisions pending, so a large folder clears gradually."""
        if not self.store:
            return
        all_photos = self.review_view.get_all_photos()
        to_delete = [p for p in all_photos if p.verdict == Verdict.DELETE]
        if not to_delete:
            QMessageBox.information(
                self, "Nothing marked for deletion",
                "No photos are marked for deletion yet. Mark some with the "
                "Delete button (or the D key), then try again.")
            return

        # Persist the latest verdicts so the store matches the review view.
        self.store.update_photos_batch(all_photos)

        _kb, _ab, del_bytes = _verdict_bytes(to_delete)
        last_copy = len(find_last_copy_deletions(all_photos))
        if not self._confirm_delete_now(len(to_delete), del_bytes, last_copy):
            return

        try:
            operator = FileOperator(self.source_folder, self.store, self.session_id)
            processed, errors = run_with_progress(
                self, "Moving photos to the Recycle Bin…",
                lambda report: operator.apply_verdicts(to_delete, report))

            # Purge records whose files are actually gone (recycled) so they
            # don't reappear as broken tiles on reload; a file that errored
            # (still present) keeps its record + DELETE mark for a retry.
            gone = [
                p.id for p in to_delete
                if not os.path.isfile(extended_path(os.path.normpath(p.filepath)))
            ]
            self.store.purge_photos(self.session_id, gone)

            msg = f"Sent {processed} photo(s) to the Recycle Bin."
            if errors:
                msg += f"\n{errors} could not be deleted (see log)."
            msg += "\n\nYour other decisions are still pending."
            QMessageBox.information(self, "Deletions Applied", msg)

            self._load_review(preserve_place=True)
        except Exception as e:
            log.exception("Delete-now failed")
            QMessageBox.critical(self, "Delete Failed", _friendly_error(e))

    def _confirm_delete_now(self, count: int, del_bytes: int, last_copy: int) -> bool:
        text = f"Send {count} photo(s) marked for deletion to the Recycle Bin now?"
        if del_bytes:
            text += (f"\n\nFrees ~{_format_bytes(del_bytes)} once you empty the "
                     "Recycle Bin.")
        text += ("\n\nThis is an interim step — your other decisions "
                 "stay pending. Recycle Bin deletions can't be undone from "
                 "PhotoBrain.")
        if last_copy:
            text += (f"\n\n⚠ {last_copy} of these is the only copy in this "
                     "batch (no kept duplicate).")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Delete marked photos now?")
        box.setText(text)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    @Slot(str)
    def _on_apply_cluster(self, cluster_id: str):
        """Apply changes for a single cluster."""
        if not self.store:
            return

        # Get cluster photos
        cluster_photos = {}
        for cid, photos in self.review_view._cluster_photos.items():
            cluster_photos[cid] = photos

        photos = cluster_photos.get(cluster_id, [])
        if not photos:
            QMessageBox.warning(self, "No Photos", "No photos found in this cluster.")
            return

        # Persist verdicts for this cluster's photos
        self.store.update_photos_batch(photos)

        # Count verdicts for this cluster only
        keep_count = sum(1 for p in photos if p.verdict == Verdict.KEEP)
        archive_count = sum(1 for p in photos if p.verdict == Verdict.ARCHIVE)
        delete_count = sum(1 for p in photos if p.verdict == Verdict.DELETE)
        review_count = sum(1 for p in photos if p.verdict == Verdict.REVIEW)

        if archive_count == 0 and delete_count == 0 and keep_count == 0:
            QMessageBox.information(
                self, "Nothing to Apply",
                "No photos in this cluster have been marked as KEEP, ARCHIVE, or DELETE.",
            )
            return

        kb, ab, db = _verdict_bytes(photos)
        dialog = ApplyConfirmDialog(
            keep_count, archive_count, delete_count, review_count, self,
            last_copy_delete_count=len(find_last_copy_deletions(photos)),
            keep_bytes=kb, archive_bytes=ab, delete_bytes=db,
            not_photos=sum(p.verdict == Verdict.ARCHIVE and p.clutter > 0 for p in photos),
            noun="file" if any(p.is_video for p in photos) else "photo",
            arrange=_arrange_named(self._settings.sort_arrange("")), source_folder=self.source_folder,
        )
        if dialog.exec() != QDialog.Accepted:
            return
        self._settings.save_sort_arrange(dialog.arrange().value)
        places = subfolders(self.store.get_photos_by_session(self.session_id), dialog.arrange(), self.source_folder)

        # Execute apply for this cluster only
        try:
            operator = FileOperator(self.source_folder, self.store, self.session_id)
            processed, errors = operator.apply_verdicts(photos, places=places)

            cluster_applied = cluster_id in operator.applied_cluster_ids
            if cluster_applied:
                self.store.update_cluster_applied(cluster_id, True)

            msg = f"Processed {processed} files in this cluster successfully."
            if errors:
                msg += f"\n{errors} files had errors (see log)."
            QMessageBox.information(self, "Apply Complete", msg)

            # Mark cluster as applied in UI and navigate to next only when all
            # of its requested filesystem operations completed.
            if cluster_applied:
                self.review_view.mark_cluster_applied(cluster_id)

        except Exception as e:
            log.exception("Cluster apply failed")
            QMessageBox.critical(self, "Apply Failed", _friendly_error(e))

    # ── Undo ─────────────────────────────────────────────

    @Slot()
    def _on_undo(self):
        if not self.store:
            return

        apply_log = self.store.get_apply_log(self.session_id)
        if not apply_log:
            QMessageBox.information(self, "Nothing to Undo", "No apply log found.")
            return

        reply = QMessageBox.question(
            self, "Put Photos Back?",
            f"This moves {sum(bool(e.photo_id) for e in apply_log):,} photos back to where they were.\n\nContinue?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        try:
            touched_cluster_ids = {
                entry.cluster_id for entry in apply_log if entry.cluster_id
            }
            operator = FileOperator(self.source_folder, self.store, self.session_id)
            restored, skipped = run_with_progress(
                self, "Putting your photos back…", operator.undo_last_apply)
            for cluster_id in touched_cluster_ids:
                self.store.update_cluster_applied(cluster_id, False)
            self.store.update_session_status(self.session_id, SessionStatus.REVIEWING)

            dialog = UndoResultDialog(restored, skipped, self)
            dialog.exec()

            self._reload_decisions()

        except Exception as e:
            log.exception("Undo failed")
            QMessageBox.critical(self, "Undo Failed", _friendly_error(e))

    @Slot()
    def _open_log_folder(self):
        """Open PhotoBrain's log folder in the system file manager (FEAT-05)."""
        folder = self.source_folder or self.setup_view.selected_folder()
        if not folder:
            QMessageBox.information(
                self, "No Log Yet",
                "Scan a folder first — logs are written next to your photos.")
            return
        log_dir = get_log_dir(folder)
        os.makedirs(log_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(log_dir))

    # ── Settings ─────────────────────────────────────────

    @Slot()
    def _show_settings(self):
        # Cache is per source folder; prefer the active session's folder,
        # else whatever is selected on the home screen.
        folder = self.source_folder or self.setup_view.selected_folder()
        dialog = SettingsDialog(
            self._phash_threshold, self._event_gap_hours, self._face_detection_enabled,
            self, source_folder=folder,
            face_min_confidence=self._face_min_confidence,
        )
        if dialog.exec() == QDialog.Accepted:
            self._phash_threshold = dialog.threshold()
            self._event_gap_hours = dialog.event_gap_hours()
            self._face_detection_enabled = dialog.face_detection_enabled()
            self._face_min_confidence = dialog.face_min_confidence()
            # Remember these as the defaults for next launch (UX-13).
            self._settings.save_scan_defaults(
                self._phash_threshold, self._keep_per_cluster,
                self._event_gap_hours, self._face_detection_enabled,
                face_min_confidence=self._face_min_confidence,
            )

    # ── Cleanup ──────────────────────────────────────────

    def _save_preferences(self):
        """Persist window + review preferences so they survive a restart."""
        try:
            self._settings.save_geometry(self.saveGeometry())
            self._settings.save_zoom(self.review_view.current_zoom())
            self._settings.save_hide_singletons(
                self.review_view.hide_singletons_enabled())
        except Exception:
            log.exception("Failed to save preferences")

    def closeEvent(self, event):
        self._save_preferences()
        if self._review_save_timer.isActive():
            self._review_save_timer.stop()
        if self.stack.currentIndex() in (VIEW_REVIEW, VIEW_CHECK):
            try:
                self._persist_review_state()
            except Exception:
                log.exception("Failed to persist review state during close")
        scan_stopped = self._ensure_scan_worker_stopped()
        if self.thumb_worker and self.thumb_worker.isRunning():
            self.thumb_worker.cancel()
            self.thumb_worker.wait(2000)
        for worker in list(self.preview_workers):
            if worker.isRunning():
                worker.cancel()
                worker.wait(2000)
        if self.store:
            if scan_stopped:
                self.store.close()
            else:
                # The worker is stuck in a long native call; closing its
                # connection from here would interrupt a live write. WAL
                # makes an unclosed connection at process exit crash-safe,
                # so leaving the store open is the lesser evil.
                log.warning(
                    "Scan worker still running at exit; skipping store close"
                )
        event.accept()
