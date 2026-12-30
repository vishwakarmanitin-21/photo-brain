"""FEAT-14, 16, 21 and 22: copying, event folders, freeing space, and files that belong together."""
import os
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from app.core.arrange import NO_DATE, Arrange, subfolders
from app.core.auto_shortlist import EXACT_COPY, NOT_FAMILY, PERHAPS_FAMILY, Suggestion
from app.core.companions import Companions, renamed_like, without_live_clips
from app.core.copy_out import Group, copy_groups, group_photos
from app.core.file_ops import FileOperator
from app.core.models import DupType, Photo, Verdict
from app.core.scanner import collect_files
from app.core.session_store import SessionStore
from app.util.paths import copy_no_overwrite, move_no_overwrite

KEEP, ASIDE = Verdict.KEEP, Verdict.ARCHIVE


def _photo(pid, taken=None, event=None, path=None, verdict=KEEP, **more) -> Photo:
    path = path or os.path.join("C:\\p", f"{pid}.jpg")
    return Photo(id=pid, filepath=path, filename=os.path.basename(path), file_size=10, exif_datetime=taken,
                 event_id=event, verdict=verdict, **more)


class ArrangeTests(unittest.TestCase):
    def _events(self, *photos):
        return subfolders(photos, Arrange.EVENTS, "C:\\p")

    def test_an_event_is_named_by_its_day(self):
        places = self._events(_photo("a", "2026-11-30T10:00:00", "e1"), _photo("b", "2026-12-02T10:00:00", "e2"))
        self.assertEqual({"a": "2026-11-30", "b": "2026-12-02"}, places)

    def test_events_of_one_day_are_told_apart(self):
        places = self._events(_photo("a", "2026-11-30T09:00:00", "e1"), _photo("b", "2026-11-30T14:00:00", "e2"),
                              _photo("c", "2026-11-30T19:00:00", "e3"), _photo("d", "2026-11-30T23:30:00", "e4"))
        self.assertEqual(["2026-11-30 morning", "2026-11-30 afternoon", "2026-11-30 evening", "2026-11-30 evening 2"],
                         [places[i] for i in "abcd"])

    def test_a_party_past_midnight_belongs_to_the_day_it_began_and_a_trip_has_both_days(self):
        party = self._events(_photo("a", "2026-11-30T20:00:00", "e"), _photo("b", "2026-12-01T02:00:00", "e"))
        self.assertEqual({"2026-11-30"}, set(party.values()))
        trip = self._events(_photo("a", "2026-11-30T20:00:00", "e"), _photo("b", "2026-12-01T12:00:00", "e"))
        self.assertEqual({"2026-11-30 to 2026-12-01"}, set(trip.values()))

    def test_a_picture_without_a_time_goes_by_the_day_in_its_name(self):
        places = self._events(_photo("a", "2024-03-13T10:00:00", "e"), _photo("IMG-20240313-WA0007"),
                              _photo("IMG-20240315-WA0001"), _photo("DSC_1234"), _photo("IMG_20249913_1"),
                              _photo("99120240313456"))
        self.assertEqual(["2024-03-13", "2024-03-13", "2024-03-15", NO_DATE, NO_DATE, NO_DATE], list(places.values()))

    def test_as_they_are_now(self):
        photos = [_photo("a", path="C:\\p\\Goa\\Day 1\\a.jpg"), _photo("b", path="C:\\p\\b.jpg"),
                  _photo("c", path="D:\\other\\c.jpg"), _photo("d", path="C:\\p\\03_KEEP\\Goa\\d.jpg")]
        self.assertEqual({"a": "Goa\\Day 1", "b": "", "c": "", "d": "Goa"}, subfolders(photos, Arrange.ORIGINAL, "C:\\p"))
        self.assertEqual({""}, set(subfolders(photos, Arrange.TOGETHER, "C:\\p").values()))


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.photos = [_photo("kept"), _photo("weaker", verdict=ASIDE), _photo("copy", verdict=ASIDE),
                       _photo("stranger", verdict=ASIDE), _photo("perhaps", verdict=ASIDE), _photo("screenshot", verdict=ASIDE),
                       _photo("may be", verdict=KEEP), _photo("dead", verdict=Verdict.REVIEW), _photo("bin", verdict=Verdict.DELETE),
                       _photo("settled", verdict=ASIDE, user_override=True)]
        self.said = {
            "kept": Suggestion(KEEP, "Best"), "weaker": Suggestion(ASIDE, "Better shot kept"), "copy": Suggestion(ASIDE, EXACT_COPY),
            "stranger": Suggestion(ASIDE, NOT_FAMILY), "perhaps": Suggestion(ASIDE, PERHAPS_FAMILY, check=True),
            "screenshot": Suggestion(ASIDE, "Screenshot", clutter=True), "may be": Suggestion(KEEP, "May be your family", check=True),
            "dead": Suggestion(Verdict.REVIEW, "Can't be read", check=True), "bin": Suggestion(ASIDE, "x"),
            "settled": Suggestion(ASIDE, "Almost as good", check=True)}

    def _groups(self, *wanted, family=True):
        return {g: [p.id for p in photos] for g, photos in group_photos(self.photos, self.said, wanted, family).items()}

    def test_three_groups_without_strangers(self):
        self.assertEqual({Group.BEST: ["kept"], Group.REST: ["weaker", "settled"], Group.CHECK: ["perhaps", "may be"]},
                         self._groups(*Group))

    def test_an_unsure_photo_counts_as_kept_if_the_unsure_ones_are_not_asked_for(self):
        self.assertEqual({Group.BEST: ["kept", "may be"]}, self._groups(Group.BEST))
        self.assertEqual({Group.REST: ["weaker", "settled"]}, self._groups(Group.REST))


class _Folder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = os.path.join(temp.name, "photos")
        self.target = os.path.join(temp.name, "copies")
        os.makedirs(self.root)

    def _file(self, name, content=None):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write((content or name).encode())
        return path

    def _files(self, folder):
        return sorted(os.path.relpath(os.path.join(d, f), folder) for d, _, names in os.walk(folder) for f in names
                      if not d.startswith(os.path.join(folder, ".photobrain")))


class CopyTests(_Folder):
    def test_several_groups_get_their_own_folders_and_one_does_not(self):
        a, b = _photo("a", path=self._file("a.jpg")), _photo("b", path=self._file("b.jpg"))
        groups = {Group.BEST: [a], Group.REST: [b], Group.CHECK: []}
        result = copy_groups(groups, {"a": "2026-11-30"}, self.target, [a, b])
        self.assertEqual((2, 0, 0), (result.copied, result.there_already, result.failed))
        self.assertEqual(["Best\\2026-11-30\\a.jpg", "Not so great\\b.jpg"], self._files(self.target))
        self.assertEqual(["a.jpg", "b.jpg"], self._files(self.root))        # the originals are untouched
        copy_groups({Group.BEST: [a]}, {}, self.target + "2", [a])
        self.assertEqual(["a.jpg"], self._files(self.target + "2"))

    def test_copying_again_adds_nothing_and_another_photo_of_that_name_gets_its_own(self):
        first, second = _photo("1", path=self._file("x/a.jpg", "one")), _photo("2", path=self._file("y/a.jpg", "two"))
        groups = {Group.BEST: [first, second]}
        copy_groups(groups, {}, self.target, [first, second])
        self.assertEqual(["a.jpg", "a_1.jpg"], self._files(self.target))
        again = copy_groups(groups, {}, self.target, [first, second])
        self.assertEqual((0, 2), (again.copied, again.there_already))
        self.assertEqual(["a.jpg", "a_1.jpg"], self._files(self.target))

    def test_a_missing_photo_is_counted_and_the_others_are_copied(self):
        there, gone = _photo("a", path=self._file("a.jpg")), _photo("b", path=os.path.join(self.root, "gone.jpg"))
        result = copy_groups({Group.BEST: [gone, there]}, {}, self.target, [there, gone])
        self.assertEqual((1, 1), (result.copied, result.failed))
        self.assertEqual(["a.jpg"], self._files(self.target))

    def test_a_copy_cut_short_leaves_nothing_behind(self):
        source = self._file("a.jpg")
        os.makedirs(self.target)

        def half(src, dst):
            with open(dst, "wb") as f:
                f.write(b"ha")
            raise OSError("the drive was unplugged")

        with patch("app.util.paths.shutil.copy2", half):
            with self.assertRaises(OSError):
                copy_no_overwrite(source, os.path.join(self.target, "a.jpg"))
            with patch("app.util.paths.os.rename", side_effect=OSError(18, "another drive")):
                with self.assertRaises(OSError):
                    move_no_overwrite(source, os.path.join(self.target, "a.jpg"))
        self.assertEqual([], self._files(self.target))
        self.assertEqual(["a.jpg"], self._files(self.root))


class CompanionTests(_Folder):
    def _video(self, name, seconds):
        path = os.path.join(self.root, name)
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
        for i in range(round(seconds * 10)):
            writer.write(np.full((48, 64, 3), 40 + i, np.uint8))
        writer.release()
        return path

    def _of(self, photo, items):
        return [os.path.basename(f) for f in Companions(items).of(photo)]

    def test_what_belongs_to_a_photo(self):
        heic = self._file("IMG_1.HEIC")
        for name in ("IMG_1.AAE", "img_1.xmp", "IMG_1.HEIC.xmp", "IMG_1.DNG", "IMG_10.AAE", "IMG_1.txt"):
            self._file(name)
        self._video("IMG_1.MOV", 2.5)
        self.assertEqual({"IMG_1.AAE", "img_1.xmp", "IMG_1.HEIC.xmp", "IMG_1.DNG", "IMG_1.MOV"}, set(self._of(heic, [heic])))

    def test_a_long_clip_or_one_with_its_own_place_stays_itself(self):
        jpg, clip = self._file("IMG_2.JPG"), self._video("IMG_2.MOV", 8)
        self.assertEqual([], self._of(jpg, [jpg]))
        short = self._video("IMG_3.MOV", 2)
        other = self._file("IMG_3.JPG")
        self.assertEqual([], self._of(other, [other, short]))
        self.assertEqual([], self._of(clip, [jpg, clip]))

    def test_two_pictures_of_one_shot_do_not_both_claim_the_raw(self):
        heic, jpg = self._file("IMG_4.HEIC"), self._file("IMG_4.JPG")
        self._file("IMG_4.DNG")
        self.assertEqual((["IMG_4.DNG"], []), (self._of(heic, [heic, jpg]), self._of(jpg, [heic, jpg])))

    def test_a_scan_shows_a_live_photo_once(self):
        photo, long_clip = self._file("IMG_5.HEIC"), self._video("IMG_6.MOV", 8)
        self._video("IMG_5.MOV", 2.5)
        self._file("IMG_6.JPG")
        found = [os.path.basename(f) for f in collect_files(self.root, with_videos=True)]
        self.assertEqual(["IMG_5.HEIC", "IMG_6.JPG", "IMG_6.MOV"], found)
        self.assertEqual([photo, long_clip], without_live_clips([photo, long_clip]))

    def test_names_follow_the_photo(self):
        self.assertEqual("K/IMG_1_1.AAE", renamed_like("C/IMG_1.AAE", "C/IMG_1.JPG", "K/IMG_1_1.JPG"))
        self.assertEqual("K/IMG_1_1.JPG.xmp", renamed_like("C/IMG_1.JPG.xmp", "C/IMG_1.JPG", "K/IMG_1_1.JPG"))


class SortTests(_Folder):
    def setUp(self):
        super().setUp()
        self.store = SessionStore(os.path.join(self.root, "s.db"))
        self.addCleanup(self.store.close)
        self.store.create_session("s", self.root)
        self.operator = FileOperator(self.root, self.store, "s")

    def _add(self, *photos):
        self.store.insert_photos_batch("s", list(photos))
        return list(photos)

    def _photos_on_disk(self):
        return [f for f in self._files(self.root) if not f.startswith("s.db")]

    def test_event_folders_companions_and_all_of_it_back_again(self):
        photos = self._add(
            _photo("a", path=self._file("Goa/IMG_1.JPG"), verdict=KEEP, cluster_id="1"),
            _photo("b", path=self._file("IMG_1.JPG", "other"), verdict=KEEP, cluster_id="2"),
            _photo("c", path=self._file("IMG_2.JPG"), verdict=ASIDE, cluster_id="3"))
        self._file("Goa/IMG_1.AAE")
        self._file("IMG_1.DNG")
        before = self._photos_on_disk()
        done, errors = self.operator.apply_verdicts(photos, places={"a": "2026-11-30", "b": "2026-11-30", "c": "2026-12-01"})
        self.assertEqual((3, 0), (done, errors))
        self.assertEqual(["03_KEEP\\2026-11-30\\IMG_1.AAE", "03_KEEP\\2026-11-30\\IMG_1.JPG",
                          "03_KEEP\\2026-11-30\\IMG_1_1.DNG", "03_KEEP\\2026-11-30\\IMG_1_1.JPG",
                          "05_SET_ASIDE\\2026-12-01\\IMG_2.JPG"], self._photos_on_disk())
        self.assertEqual((3, 0), self.operator.undo_last_apply())      # photos, not files
        self.assertEqual(before, self._photos_on_disk())
        self.assertFalse(any(d.startswith("0") for d in os.listdir(self.root)))    # no empty folders left
        self.assertEqual({"a": "Goa", "b": "", "c": ""}, {
            p.id: os.path.relpath(os.path.dirname(p.filepath), self.root).replace(".", "") for p in self.store.get_photos_by_session("s")})

    def test_undo_leaves_a_folder_the_user_put_something_in(self):
        photos = self._add(_photo("a", path=self._file("a.jpg"), verdict=KEEP))
        self.operator.apply_verdicts(photos, places={"a": "2026-11-30"})
        self._file("03_KEEP/2026-11-30/mine.txt")
        self.operator.undo_last_apply()
        self.assertEqual(["03_KEEP\\2026-11-30\\mine.txt", "a.jpg"], self._photos_on_disk())

    def test_sorting_again_after_one_failed_does_not_move_the_others_twice(self):
        photos = self._add(_photo("a", path=self._file("a.jpg"), verdict=KEEP, cluster_id="1"),
                           _photo("b", path=self._file("b.jpg"), verdict=KEEP, cluster_id="1"))
        real = move_no_overwrite

        def locked(src, dest):
            if src.endswith("b.jpg"):
                raise PermissionError("open in another program")
            return real(src, dest)

        with patch("app.core.file_ops.move_no_overwrite", locked):
            self.assertEqual((1, 1), self.operator.apply_verdicts(photos))
        self.assertEqual((1, 0), self.operator.apply_verdicts(self.store.get_photos_by_session("s")))
        self.assertEqual(["03_KEEP\\a.jpg", "03_KEEP\\b.jpg"], self._photos_on_disk())
        self.assertEqual({"1"}, self.operator.applied_cluster_ids)

    def _recycled(self, fail=()):
        def recycle(paths):
            for path in [paths] if isinstance(paths, str) else paths:
                if os.path.basename(path) in fail:
                    raise OSError("in use")
                self.assertTrue(os.path.isfile(path))
                os.remove(path)
        return patch("app.core.file_ops.send2trash", side_effect=recycle)

    def test_freeing_space_takes_the_set_aside_photos_only(self):
        photos = self._add(
            _photo("kept", path=self._file("kept.jpg"), verdict=KEEP),
            _photo("weak", path=self._file("weak.jpg"), verdict=ASIDE),
            _photo("copy", path=self._file("copy.jpg"), verdict=ASIDE, dup_type=DupType.EXACT),
            _photo("bill", path=self._file("bill.png"), verdict=ASIDE, clutter=0.9),
            _photo("used", path=self._file("used.jpg"), verdict=ASIDE))
        self._file("weak.aae")
        self.operator.apply_verdicts(photos)
        self._file("05_SET_ASIDE/mine.jpg")         # put there by the user
        with self._recycled(fail=("used.jpg",)):
            with patch("app.core.file_ops._RECYCLED_AT_ONCE", 1):
                self.assertEqual((2, 1), self.operator.recycle_set_aside())
        self.assertEqual(["03_KEEP\\kept.jpg", "05_SET_ASIDE\\mine.jpg", "05_SET_ASIDE\\used.jpg", "06_NOT_PHOTOS\\bill.png"],
                         self._photos_on_disk())
        self.assertEqual({"kept", "bill", "used"}, {p.id for p in self.store.get_photos_by_session("s")})
        self.assertEqual((3, 0), self.operator.undo_last_apply())      # the rest can still go back

    def test_a_deleted_photo_takes_its_raw_along(self):
        photos = self._add(_photo("a", path=self._file("a.jpg"), verdict=Verdict.DELETE))
        self._file("a.cr2")
        with self._recycled():
            self.assertEqual((1, 0), self.operator.apply_verdicts(photos))
        self.assertEqual([], self._photos_on_disk())
        self.assertEqual((0, 1), self.operator.undo_last_apply())


if __name__ == "__main__":
    unittest.main()
