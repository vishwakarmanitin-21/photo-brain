"""File operations for apply/undo — safe moves with logging."""
import os
import csv
import json
import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable, Collection, Mapping, Optional

from send2trash import send2trash

from app.core.companions import Companions, renamed_like
from app.core.copy_out import copy_photos
from app.core.models import Photo, Verdict, ApplyLogEntry
from app.core.session_store import SessionStore
from app.util.paths import (
    KEEP_FOLDER, DUPLICATES_FOLDER, NOT_PHOTOS_FOLDER, SET_ASIDE_FOLDER, OUTPUT_FOLDERS,
    get_output_dir, get_log_dir, resolve_collision,
    extended_path, move_no_overwrite,
)

log = logging.getLogger("photobrain.file_ops")

_RECYCLED_AT_ONCE = 50


def export_photos(
    photos: list[Photo], dest_dir: str,
    progress: Optional[Callable[[int, int], None]] = None,
) -> tuple[int, int]:
    """Copy each photo's file into dest_dir, leaving the originals in place.

    The best-of shortlist export (O2): hand a folder of just the keepers to
    someone without moving or altering the library. `progress(done, total)` is
    called as it goes. Returns (copied, errors).
    """
    result = copy_photos([(photo, dest_dir) for photo in photos], photos, progress)
    return result.copied + result.there_already, result.failed


class FileOperator:
    def __init__(self, source_folder: str, store: SessionStore, session_id: str):
        self.source_folder = source_folder
        self.store = store
        self.session_id = session_id
        self.processed_cluster_ids: set[str] = set()
        self.failed_cluster_ids: set[str] = set()
        self._spares: set[str] = set()      # photos with the same file in a safer place

    def apply_verdicts(
        self, photos: list[Photo],
        progress: Optional[Callable[[int, int], None]] = None,
        places: Optional[Mapping[str, str]] = None,
    ) -> tuple[int, int]:
        """Move/delete photos based on verdicts, each with the files that belong to it.

        - KEEP: moved to 03_KEEP folder
        - ARCHIVE: moved to archive folders (safe, reversible); 04_DUPLICATES gets only
          files whose exact copy is somewhere else, so emptying it never loses a photo
        - DELETE: sent to system Recycle Bin (not reversible from app)
        - REVIEW: skipped

        `places`: by photo id, the subfolder of 03_KEEP and the others it goes to
        (app.core.arrange). `progress(done, total)` is called as it goes.
        Returns (processed_count, error_count).
        """
        entries: list[ApplyLogEntry] = []
        self.processed_cluster_ids.clear()
        self.failed_cluster_ids.clear()
        processed = 0
        errors = 0
        now = datetime.now(timezone.utc).isoformat()
        everything = {p.id: p for p in [*self.store.get_photos_by_session(self.session_id), *photos]}
        companions = Companions(p.filepath for p in everything.values())
        self._spares = self._spare_copies(everything.values(), {p.id for p in photos})

        for number, photo in enumerate(photos):
            if progress:
                progress(number, len(photos))
            if photo.verdict == Verdict.REVIEW:
                continue  # Skip undecided

            entry = None
            try:
                # Normalize path separators — send2trash uses \\?\ prefix
                # on Windows which requires pure backslashes
                filepath = os.path.normpath(photo.filepath)

                if not os.path.isfile(extended_path(filepath)):
                    log.warning("Source file missing: %s", filepath)
                    if photo.cluster_id:
                        self.failed_cluster_ids.add(photo.cluster_id)
                    errors += 1
                    continue

                extras = companions.of(filepath)
                if photo.verdict == Verdict.DELETE:
                    entry = ApplyLogEntry(
                        photo_id=photo.id,
                        original_path=filepath,
                        destination_path="[RECYCLE BIN]",
                        verdict=photo.verdict.value,
                        dup_type=photo.dup_type.value,
                        destination_folder="[RECYCLE BIN]",
                        cluster_id=photo.cluster_id or "",
                        timestamp=now,
                    )
                else:
                    # KEEP or ARCHIVE — move to destination folder
                    dest_folder_name = self._get_dest_folder(photo)
                    dest_dir = os.path.join(
                        get_output_dir(self.source_folder, dest_folder_name),
                        (places or {}).get(photo.id, ""),
                    ).rstrip(os.sep)
                    if os.path.normcase(os.path.dirname(filepath)) == os.path.normcase(os.path.normpath(dest_dir)):
                        # Moved by an earlier attempt that failed for another photo.
                        if photo.cluster_id:
                            self.processed_cluster_ids.add(photo.cluster_id)
                        continue
                    os.makedirs(extended_path(dest_dir), exist_ok=True)
                    dest_path = os.path.join(dest_dir, photo.filename)
                    dest_path = resolve_collision(dest_path)

                    entry = ApplyLogEntry(
                        photo_id=photo.id,
                        original_path=filepath,
                        destination_path=dest_path,
                        verdict=photo.verdict.value,
                        dup_type=photo.dup_type.value,
                        destination_folder=dest_folder_name,
                        cluster_id=photo.cluster_id or "",
                        timestamp=now,
                    )

                # Commit the undo plan before mutating the filesystem. If the
                # process dies after this point, recovery still has a record.
                entry.db_id = self.store.insert_apply_log_entry(
                    self.session_id, entry,
                )

                if photo.verdict == Verdict.DELETE:
                    # Permanent delete — send to Recycle Bin
                    send2trash(filepath)
                else:
                    final_dest = move_no_overwrite(
                        filepath, entry.destination_path,
                    )
                    if final_dest != entry.destination_path:
                        # The planned name got taken between planning and
                        # moving — keep the journal pointing at reality.
                        entry.destination_path = final_dest
                        self.store.update_apply_log_destination(
                            entry.db_id, final_dest,
                        )
                    self.store.update_photo_path(photo.id, final_dest)

                entries.append(entry)
                if photo.cluster_id:
                    self.processed_cluster_ids.add(photo.cluster_id)
                processed += 1
                for extra in extras:
                    try:
                        entries.append(self._take_along(extra, entry))
                    except OSError as e:
                        log.error("Failed to take %s along: %s", extra, e)
                        errors += 1

            except Exception as e:
                log.error("Failed to process %s: %s", photo.filepath, e)
                if photo.cluster_id:
                    self.failed_cluster_ids.add(photo.cluster_id)
                # Remove the plan only when the source still proves no
                # destructive mutation completed. Some filesystem APIs can
                # raise after doing part (or all) of the requested operation;
                # in that ambiguous case the recovery record must survive.
                if entry is not None and entry.db_id is not None:
                    if os.path.exists(extended_path(entry.original_path)):
                        try:
                            self.store.delete_apply_log_entry(entry.db_id)
                        except Exception:
                            log.exception(
                                "Failed to remove unused journal entry %s",
                                entry.db_id,
                            )
                    else:
                        log.warning(
                            "Retaining journal entry %s after ambiguous failure",
                            entry.db_id,
                        )
                errors += 1

        # CSV/JSON are human-readable end-of-run summaries. SQLite above is
        # the crash-safe undo journal and is committed before every mutation.
        if entries:
            self._write_logs(entries, now)

        log.info("Apply complete: %d processed, %d errors", processed, errors)
        return processed, errors

    def _take_along(self, extra: str, photo_entry: ApplyLogEntry) -> ApplyLogEntry:
        """Move a file that belongs to a photo after it. Its journal row has no photo id."""
        recycle = photo_entry.verdict == Verdict.DELETE.value
        entry = replace(
            photo_entry, photo_id="", db_id=None, original_path=extra,
            destination_path=photo_entry.destination_path if recycle else resolve_collision(
                renamed_like(extra, photo_entry.original_path, photo_entry.destination_path)))
        self.store.insert_apply_log_entry(self.session_id, entry)
        try:
            if recycle:
                send2trash(extra)
            else:
                moved_to = move_no_overwrite(extra, entry.destination_path)
                if moved_to != entry.destination_path:
                    entry.destination_path = moved_to
                    self.store.update_apply_log_destination(entry.db_id, moved_to)
        except OSError:
            if os.path.exists(extended_path(extra)):
                self.store.delete_apply_log_entry(entry.db_id)
            raise
        return entry

    @property
    def applied_cluster_ids(self) -> set[str]:
        """Clusters with completed work and no failed file operations."""
        return self.processed_cluster_ids - self.failed_cluster_ids

    def _spare_copies(self, everything: Collection[Photo], moving: set[str]) -> set[str]:
        """The set-aside photos that may go to 04_DUPLICATES. People empty that folder, so
        one file of every photo has to be outside it: a kept one, one that stays where it
        is, or else the best of those being set aside (SAFE-14)."""
        same: dict[str, list[Photo]] = {}
        for photo in everything:
            if photo.sha256:
                same.setdefault(photo.sha256, []).append(photo)
        # What an earlier, interrupted sort put there stays there.
        spares = {p.id for p in everything if p.id in moving and self._sorted_into(p) == DUPLICATES_FOLDER}
        for copies in same.values():
            leaving = [p for p in copies if p.id in moving and p.verdict == Verdict.ARCHIVE
                       and self._sorted_into(p) is None]
            if len(copies) < 2 or not leaving:
                continue
            leaving_ids = {p.id for p in leaving}
            safe = any(
                p.id not in leaving_ids and self._sorted_into(p) != DUPLICATES_FOLDER
                and not (p.id in moving and p.verdict == Verdict.DELETE)
                and os.path.isfile(extended_path(p.filepath)) for p in copies)
            if not safe:
                there = [p for p in leaving if os.path.isfile(extended_path(p.filepath))]
                if there:       # the same choice as in clustering, so the reasons on screen agree
                    leaving_ids.discard(min(there, key=lambda p: (-p.quality_score, p.filepath)).id)
            spares |= leaving_ids
        return spares

    def _sorted_into(self, photo: Photo) -> Optional[str]:
        """The folder of ours the photo is in already, if any."""
        path = os.path.normcase(os.path.normpath(photo.filepath))
        for name in OUTPUT_FOLDERS:
            if path.startswith(os.path.normcase(os.path.normpath(os.path.join(self.source_folder, name))) + os.sep):
                return name
        return None

    def _get_dest_folder(self, photo: Photo) -> str:
        if photo.verdict == Verdict.KEEP:
            return KEEP_FOLDER

        if photo.clutter > 0:
            return NOT_PHOTOS_FOLDER
        return DUPLICATES_FOLDER if photo.id in self._spares else SET_ASIDE_FOLDER

    def _write_logs(self, all_entries: list[ApplyLogEntry], timestamp: str):
        entries = all_entries
        photos = [e for e in all_entries if e.photo_id]
        log_dir = get_log_dir(self.source_folder)
        safe_ts = timestamp.replace(":", "-").replace(".", "-")[:19]

        # CSV log
        csv_path = os.path.join(log_dir, f"apply_{safe_ts}.csv")
        try:
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "photo_id", "original_path", "destination_path",
                    "verdict", "dup_type", "destination_folder",
                    "cluster_id", "timestamp",
                ])
                for e in entries:
                    writer.writerow([
                        e.photo_id, e.original_path, e.destination_path,
                        e.verdict, e.dup_type, e.destination_folder,
                        e.cluster_id, e.timestamp,
                    ])
        except Exception as ex:
            log.error("Failed to write CSV log: %s", ex)

        # JSON log
        json_path = os.path.join(log_dir, f"apply_{safe_ts}.json")
        try:
            data = {
                "session_id": self.session_id,
                "applied_at": timestamp,
                "source_folder": self.source_folder,
                "entries": [
                    {
                        "photo_id": e.photo_id,
                        "original_path": e.original_path,
                        "destination_path": e.destination_path,
                        "verdict": e.verdict,
                        "dup_type": e.dup_type,
                        "destination_folder": e.destination_folder,
                        "cluster_id": e.cluster_id,
                        "timestamp": e.timestamp,
                    }
                    for e in entries
                ],
                "summary": {
                    "total_processed": len(photos),
                    "kept": sum(1 for e in photos if e.verdict == "KEEP"),
                    "archived": sum(1 for e in photos if e.verdict == "ARCHIVE"),
                    "deleted": sum(1 for e in photos if e.verdict == "DELETE"),
                    "archived_dupes": sum(
                        1 for e in photos
                        if e.destination_folder == DUPLICATES_FOLDER
                    ),
                    "set_aside": sum(
                        1 for e in photos
                        if e.destination_folder == SET_ASIDE_FOLDER
                    ),
                    "not_photos": sum(
                        1 for e in photos
                        if e.destination_folder == NOT_PHOTOS_FOLDER
                    ),
                },
            }
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as ex:
            log.error("Failed to write JSON log: %s", ex)

        self.store.update_session_apply_log(self.session_id, json_path)

    def undo_last_apply(
        self, progress: Optional[Callable[[int, int], None]] = None,
    ) -> tuple[int, int]:
        """Undo the last apply by moving files back. Returns (restored, skipped) photos."""
        entries = self.store.get_apply_log(self.session_id)
        if not entries:
            return 0, 0

        restored = 0
        skipped = 0
        resolved_entry_ids: list[int] = []

        # Reverse order for undo
        for number, entry in enumerate(reversed(entries)):
            if progress:
                progress(number, len(entries))
            try:
                # Cannot undo permanent deletes (sent to Recycle Bin)
                if entry.verdict == "DELETE":
                    log.info("Skipping deleted file (in Recycle Bin): %s", entry.original_path)
                    skipped += bool(entry.photo_id)
                    if entry.db_id is not None:
                        # Recycle Bin operations cannot be retried by app Undo;
                        # the end-of-run JSON remains the permanent audit log.
                        resolved_entry_ids.append(entry.db_id)
                    continue

                if not os.path.isfile(extended_path(entry.destination_path)):
                    if os.path.isfile(extended_path(entry.original_path)):
                        # Crash after journaling but before the move, or the
                        # user already restored it manually: desired state is
                        # satisfied, so this journal row is resolved.
                        log.info("File already at original path: %s", entry.original_path)
                        self.store.update_photo_path(
                            entry.photo_id, entry.original_path,
                        )
                        restored += bool(entry.photo_id)
                        if entry.db_id is not None:
                            resolved_entry_ids.append(entry.db_id)
                    else:
                        log.warning("File no longer at destination: %s", entry.destination_path)
                        skipped += bool(entry.photo_id)
                    continue

                # Ensure original directory exists
                orig_dir = os.path.dirname(entry.original_path)
                os.makedirs(extended_path(orig_dir), exist_ok=True)

                # Never overwrite whatever now occupies the original path —
                # move_no_overwrite suffixes _1, _2, ... when it is taken.
                restore_path = move_no_overwrite(
                    entry.destination_path, entry.original_path,
                )
                if restore_path != entry.original_path:
                    log.warning(
                        "Original path occupied, restored to: %s", restore_path
                    )
                self.store.update_photo_path(entry.photo_id, restore_path)
                restored += bool(entry.photo_id)
                if entry.db_id is not None:
                    resolved_entry_ids.append(entry.db_id)

            except Exception as e:
                log.error("Failed to undo move for %s: %s", entry.photo_id, e)
                skipped += 1

        # Keep unresolved rows (locked/missing files) so Undo remains
        # available and can retry them later.
        self.store.delete_apply_log_entries(resolved_entry_ids)

        self._remove_empty_folders(entries)
        log.info("Undo complete: %d restored, %d skipped", restored, skipped)
        return restored, skipped

    def _remove_empty_folders(self, entries: list[ApplyLogEntry]) -> None:
        """Remove the folders the photos were sorted into, those that are empty now."""
        tops = {os.path.normcase(os.path.join(os.path.normpath(self.source_folder), name)) for name in OUTPUT_FOLDERS}
        emptied = {os.path.normpath(os.path.dirname(e.destination_path)) for e in entries
                   if e.verdict != Verdict.DELETE.value} | tops
        for folder in sorted(emptied, key=len, reverse=True):
            while any(os.path.normcase(folder) == top or os.path.normcase(folder).startswith(top + os.sep) for top in tops):
                try:
                    os.rmdir(extended_path(folder))     # refuses a folder with anything in it
                except OSError:
                    break
                folder = os.path.dirname(folder)

    def set_aside_entries(self) -> list[ApplyLogEntry]:
        """What was sorted into the folders for weaker shots and copies and is still there.

        Not 06_NOT_PHOTOS: a bill or an ID card can be in it.
        """
        return [e for e in self.store.get_apply_log(self.session_id)
                if e.destination_folder in (DUPLICATES_FOLDER, SET_ASIDE_FOLDER)
                and os.path.isfile(extended_path(e.destination_path))]

    def recycle_set_aside(
        self, progress: Optional[Callable[[int, int], None]] = None,
    ) -> tuple[int, int]:
        """Move the set-aside photos to the Recycle Bin (FEAT-21). Returns (photos moved, failed).

        They leave the journal, since only Windows can bring them back from there.
        """
        entries = self.set_aside_entries()
        gone: list[ApplyLogEntry] = []
        for start in range(0, len(entries), _RECYCLED_AT_ONCE):
            if progress:
                progress(start, len(entries))
            some = entries[start:start + _RECYCLED_AT_ONCE]
            try:
                send2trash([os.path.normpath(e.destination_path) for e in some])
            except Exception:       # one file in use stops them all: try each by itself
                for entry in some:
                    if os.path.exists(extended_path(entry.destination_path)):
                        try:
                            send2trash(os.path.normpath(entry.destination_path))
                        except Exception as error:
                            log.error("Failed to recycle %s: %s", entry.destination_path, error)
            gone += [e for e in some if not os.path.exists(extended_path(e.destination_path))]
        self.store.delete_apply_log_entries([e.db_id for e in gone])
        photos = [e.photo_id for e in gone if e.photo_id]
        self.store.purge_photos(self.session_id, photos)
        self._remove_empty_folders(gone)
        failed = sum(bool(e.photo_id) for e in entries) - len(photos)
        log.info("Recycled %d set-aside photos, %d failed", len(photos), failed)
        return len(photos), failed
