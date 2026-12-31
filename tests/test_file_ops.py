import os
import tempfile
import unittest
from unittest.mock import patch

from app.core.file_ops import FileOperator
from app.core.models import DupType, Photo, Verdict
from app.core.scanner import collect_files
from app.core.session_store import SessionStore
from app.util.paths import move_no_overwrite as real_move


class FileOperatorJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.source = self.temp_dir.name
        self.store = SessionStore(os.path.join(self.source, "session.db"))
        self.session_id = "session-1"
        self.store.create_session(self.session_id, self.source)
        self.operator = FileOperator(self.source, self.store, self.session_id)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def _photo(self, filename="photo.jpg"):
        path = os.path.join(self.source, filename)
        with open(path, "wb") as handle:
            handle.write(b"test image bytes")
        return Photo(
            id=filename,
            filepath=path,
            filename=filename,
            file_size=os.path.getsize(path),
            verdict=Verdict.KEEP,
            dup_type=DupType.NONE,
            cluster_id="cluster-1",
        )

    def test_move_is_journaled_before_filesystem_mutation(self):
        photo = self._photo()

        def assert_journal_then_move(source, destination):
            entries = self.store.get_apply_log(self.session_id)
            self.assertEqual(1, len(entries))
            self.assertEqual(source, entries[0].original_path)
            self.assertEqual(destination, entries[0].destination_path)
            self.assertIsNotNone(entries[0].db_id)
            return real_move(source, destination)

        with patch(
            "app.core.file_ops.move_no_overwrite",
            side_effect=assert_journal_then_move,
        ):
            processed, errors = self.operator.apply_verdicts([photo])

        self.assertEqual((1, 0), (processed, errors))
        self.assertFalse(os.path.exists(photo.filepath))
        destination = self.store.get_apply_log(self.session_id)[0].destination_path
        self.assertTrue(os.path.exists(destination))

    def test_failed_move_removes_unused_journal_plan(self):
        photo = self._photo()

        with patch(
            "app.core.file_ops.move_no_overwrite",
            side_effect=OSError("locked"),
        ):
            processed, errors = self.operator.apply_verdicts([photo])

        self.assertEqual((0, 1), (processed, errors))
        self.assertTrue(os.path.exists(photo.filepath))
        self.assertEqual([], self.store.get_apply_log(self.session_id))

    def test_journal_survives_exception_after_source_disappears(self):
        photo = self._photo()

        def move_then_raise(source, destination):
            real_move(source, destination)
            raise OSError("late filesystem error")

        with patch(
            "app.core.file_ops.move_no_overwrite",
            side_effect=move_then_raise,
        ):
            processed, errors = self.operator.apply_verdicts([photo])

        self.assertEqual((0, 1), (processed, errors))
        self.assertFalse(os.path.exists(photo.filepath))
        entries = self.store.get_apply_log(self.session_id)
        self.assertEqual(1, len(entries))
        self.assertTrue(os.path.exists(entries[0].destination_path))

    def test_only_successful_touched_clusters_are_applied(self):
        successful = self._photo("successful.jpg")
        successful.cluster_id = "successful-cluster"
        missing = self._photo("missing.jpg")
        missing.cluster_id = "failed-cluster"
        os.remove(missing.filepath)
        undecided = self._photo("undecided.jpg")
        undecided.cluster_id = "untouched-cluster"
        undecided.verdict = Verdict.REVIEW

        processed, errors = self.operator.apply_verdicts(
            [successful, missing, undecided],
        )

        self.assertEqual((1, 1), (processed, errors))
        self.assertEqual({"successful-cluster"}, self.operator.applied_cluster_ids)

    def test_cluster_with_partial_failure_remains_unapplied(self):
        first = self._photo("first.jpg")
        first.cluster_id = "cluster-1"
        second = self._photo("second.jpg")
        second.cluster_id = "cluster-1"

        def fail_second(source, destination):
            if source == second.filepath:
                raise OSError("locked")
            return real_move(source, destination)

        with patch(
            "app.core.file_ops.move_no_overwrite", side_effect=fail_second,
        ):
            processed, errors = self.operator.apply_verdicts([first, second])

        self.assertEqual((1, 1), (processed, errors))
        self.assertEqual(set(), self.operator.applied_cluster_ids)

    def test_undo_keeps_failed_restore_for_retry(self):
        first = self._photo("first.jpg")
        second = self._photo("second.jpg")
        self.operator.apply_verdicts([first, second])
        entries = self.store.get_apply_log(self.session_id)
        locked_destination = next(
            entry.destination_path for entry in entries
            if entry.photo_id == second.id
        )

        def fail_locked(source, destination):
            if source == locked_destination:
                raise OSError("locked")
            return real_move(source, destination)

        with patch(
            "app.core.file_ops.move_no_overwrite", side_effect=fail_locked,
        ):
            restored, skipped = self.operator.undo_last_apply()

        self.assertEqual((1, 1), (restored, skipped))
        remaining = self.store.get_apply_log(self.session_id)
        self.assertEqual([second.id], [entry.photo_id for entry in remaining])
        self.assertTrue(os.path.exists(locked_destination))

        restored, skipped = self.operator.undo_last_apply()
        self.assertEqual((1, 0), (restored, skipped))
        self.assertEqual([], self.store.get_apply_log(self.session_id))
        self.assertTrue(os.path.exists(second.filepath))

    def test_weaker_shots_and_exact_copies_go_to_plainly_named_folders(self):
        photo = self._photo()
        photo.verdict = Verdict.ARCHIVE
        self.assertEqual("05_SET_ASIDE", self.operator._get_dest_folder(photo))
        photo.verdict = Verdict.KEEP
        self.assertEqual("03_KEEP", self.operator._get_dest_folder(photo))

    # ── SAFE-14: emptying 04_DUPLICATES never loses a photo ──
    def _copies(self, verdicts, content="same"):
        photos = []
        for number, verdict in enumerate(verdicts):
            photo = self._photo(f"copy{number}.jpg")
            photo.verdict, photo.sha256, photo.dup_type = verdict, content, DupType.EXACT
            photo.quality_score = 0.5
            photos.append(photo)
        self.store.insert_photos_batch(self.session_id, photos)
        return photos

    def _folder_of(self, photo):
        entry = next(e for e in self.store.get_apply_log(self.session_id) if e.photo_id == photo.id)
        return entry.destination_folder

    def test_when_every_copy_is_set_aside_one_stays_out_of_the_copies_folder(self):
        photos = self._copies([Verdict.ARCHIVE] * 3)
        self.operator.apply_verdicts(photos)
        self.assertEqual(["05_SET_ASIDE", "04_DUPLICATES", "04_DUPLICATES"], [self._folder_of(p) for p in photos])

    def test_the_better_copy_is_the_one_that_stays_out(self):
        photos = self._copies([Verdict.ARCHIVE] * 2)
        photos[1].quality_score = 0.9
        self.operator.apply_verdicts(photos)
        self.assertEqual(["04_DUPLICATES", "05_SET_ASIDE"], [self._folder_of(p) for p in photos])

    def test_copies_of_a_kept_photo_all_go_to_the_copies_folder(self):
        photos = self._copies([Verdict.ARCHIVE, Verdict.KEEP, Verdict.ARCHIVE])
        self.operator.apply_verdicts(photos)
        self.assertEqual(["04_DUPLICATES", "03_KEEP", "04_DUPLICATES"], [self._folder_of(p) for p in photos])

    def test_a_copy_that_was_not_decided_stays_and_counts(self):
        photos = self._copies([Verdict.ARCHIVE, Verdict.REVIEW])
        self.operator.apply_verdicts(photos)
        self.assertEqual("04_DUPLICATES", self._folder_of(photos[0]))
        self.assertTrue(os.path.exists(photos[1].filepath))

    def test_a_kept_copy_that_is_gone_from_the_disk_does_not_count(self):
        photos = self._copies([Verdict.ARCHIVE, Verdict.KEEP])
        os.remove(photos[1].filepath)
        self.operator.apply_verdicts(photos)
        self.assertEqual("05_SET_ASIDE", self._folder_of(photos[0]))

    def test_the_last_copy_sorted_later_does_not_join_the_others(self):
        photos = self._copies([Verdict.ARCHIVE, Verdict.REVIEW])
        self.operator.apply_verdicts(photos)
        late = next(p for p in self.store.get_photos_by_session(self.session_id) if p.id == photos[1].id)
        late.verdict = Verdict.ARCHIVE
        self.operator.apply_verdicts([late])
        self.assertEqual("05_SET_ASIDE", self._folder_of(late))

    def test_sorting_again_after_a_failure_leaves_moved_copies_where_they_are(self):
        self.operator.apply_verdicts(self._copies([Verdict.ARCHIVE] * 2))
        again = self.store.get_photos_by_session(self.session_id)
        before = sorted(p.filepath for p in again)
        self.assertEqual((0, 0), self.operator.apply_verdicts(again))
        self.assertEqual(before, sorted(p.filepath for p in self.store.get_photos_by_session(self.session_id)))

    def test_folders_from_before_the_rename_are_still_skipped_and_tidied(self):
        for name in ("04_ARCHIVE_DUPES", "05_ARCHIVE_LOW_QUALITY", "05_SET_ASIDE"):
            folder = os.path.join(self.source, name)
            os.makedirs(folder)
            with open(os.path.join(folder, "sorted.jpg"), "wb") as f:
                f.write(b"x")
        self.assertEqual([], [p for p in collect_files(self.source) if p.endswith("sorted.jpg")])

    def test_undo_resolves_write_ahead_plan_when_source_is_already_original(self):
        photo = self._photo()
        from app.core.models import ApplyLogEntry

        entry = ApplyLogEntry(
            photo_id=photo.id,
            original_path=photo.filepath,
            destination_path=os.path.join(self.source, "03_KEEP", photo.filename),
            verdict="KEEP",
            dup_type="none",
            destination_folder="03_KEEP",
            cluster_id="cluster-1",
            timestamp="2026-07-11T00:00:00+00:00",
        )
        self.store.insert_apply_log_entry(self.session_id, entry)

        restored, skipped = self.operator.undo_last_apply()

        self.assertEqual((1, 0), (restored, skipped))
        self.assertTrue(os.path.exists(photo.filepath))
        self.assertEqual([], self.store.get_apply_log(self.session_id))

    def test_apply_and_undo_keep_saved_path_in_sync(self):
        photo = self._photo()
        original_path = photo.filepath
        self.store.insert_photos_batch(self.session_id, [photo])

        processed, errors = self.operator.apply_verdicts([photo])

        self.assertEqual((1, 0), (processed, errors))
        moved = self.store.get_photos_by_session(self.session_id)[0]
        self.assertNotEqual(original_path, moved.filepath)
        self.assertEqual(
            self.store.get_apply_log(self.session_id)[0].destination_path,
            moved.filepath,
        )
        self.assertTrue(os.path.isfile(moved.filepath))

        restored, skipped = self.operator.undo_last_apply()

        self.assertEqual((1, 0), (restored, skipped))
        saved = self.store.get_photos_by_session(self.session_id)[0]
        self.assertEqual(original_path, saved.filepath)
        self.assertEqual("photo.jpg", saved.filename)
        self.assertTrue(os.path.isfile(saved.filepath))

    def test_collision_restore_updates_path_and_can_be_reapplied(self):
        photo = self._photo()
        original_path = photo.filepath
        self.store.insert_photos_batch(self.session_id, [photo])
        self.assertEqual((1, 0), self.operator.apply_verdicts([photo]))

        # Another file takes the old name before Undo. The restored photo must
        # get a new name rather than replacing this file.
        with open(original_path, "wb") as handle:
            handle.write(b"different photo")

        self.assertEqual((1, 0), self.operator.undo_last_apply())
        restored_photo = self.store.get_photos_by_session(self.session_id)[0]
        self.assertEqual("photo_1.jpg", restored_photo.filename)
        self.assertEqual(
            os.path.join(self.source, "photo_1.jpg"),
            restored_photo.filepath,
        )
        self.assertTrue(os.path.isfile(original_path))
        self.assertTrue(os.path.isfile(restored_photo.filepath))

        processed, errors = self.operator.apply_verdicts([restored_photo])

        self.assertEqual((1, 0), (processed, errors))
        reapplied = self.store.get_photos_by_session(self.session_id)[0]
        self.assertEqual("photo_1.jpg", reapplied.filename)
        self.assertTrue(os.path.isfile(reapplied.filepath))
        self.assertTrue(os.path.isfile(original_path))


if __name__ == "__main__":
    unittest.main()
