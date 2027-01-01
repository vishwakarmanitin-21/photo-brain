"""FEAT-13: videos go through the scan and the final check like photos."""
import os
import struct
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from app.core import faces, video
from app.core.auto_shortlist import NEAR_FAMILY, NOT_FAMILY, PERHAPS_FAMILY, Amount, suggest
from app.core.family import FamilyMatch
from app.core.models import Face, Photo, Verdict
from app.core.pipeline import AnalysisOptions, analyze
from app.core.scanner import collect_files
from app.core.session_store import SessionStore
from app.core.thumbnails import ThumbnailCache
from app.ui.face_marks import face_marks
from app.ui.final_check_view import FinalCheckView
from app.ui.image_loading import load_bounded_image
from app.ui.photo_viewer import PhotoViewer
from app.ui.setup_view import SetupView, _FolderCountWorker

_app = QApplication.instance() or QApplication([])


def _scene(seed, size=(320, 240)):
    small = np.random.default_rng(seed).integers(0, 255, (9, 12, 3), dtype=np.uint8)
    return cv2.resize(small, size, interpolation=cv2.INTER_NEAREST)


def _write(path, seconds=4.0, seed=1, size=(320, 240), light=1.0):
    """A video that shows another scene every second."""
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10, size)
    for i in range(round(seconds * 10)):
        writer.write((_scene(seed * 100 + i // 10, size) * light).astype(np.uint8))
    writer.release()


def _video(name, size=1000, group=None, **fields):
    defaults = dict(sharpness=80.0, brightness=120.0, quality_score=0.6, duration=10.0, sha256=name)
    return Photo(id=name, filepath=f"C:/x/{name}.mp4", filename=f"{name}.mp4", file_size=size,
                 cluster_id=group or f"c-{name}", **(defaults | fields))


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.folder = self._folder.name

    def path(self, name):
        return os.path.join(self.folder, name)

    def test_what_a_video_says(self):
        _write(self.path("Fête 1.mp4"))     # not plain ASCII, as phones and people do
        look = video.look_into(self.path("Fête 1.mp4"))
        self.assertAlmostEqual(4.0, look.seconds, delta=0.2)
        self.assertGreater(look.sharpness, 10)
        self.assertEqual(3, len(look.hashes))
        self.assertEqual((240, 320, 3), video.read_frame(self.path("Fête 1.mp4"), look.still_at).shape)

    def test_a_broken_video_is_not_a_crash(self):
        with open(self.path("bad.mp4"), "wb") as f:
            f.write(b"not a video" * 100)
        self.assertIsNone(video.look_into(self.path("bad.mp4")))
        self.assertIsNone(video.read_frame(self.path("bad.mp4"), 1.0))
        self.assertIsNone(video.taken_at(self.path("bad.mp4")))
        self.assertTrue(load_bounded_image(self.path("bad.mp4"), 300, 1.0).isNull())

    def test_date_from_the_name_then_from_the_file(self):
        self.assertEqual("2024-06-11T15:30:00", video.taken_at("C:/x/VID_20240611_153000.mp4"))
        self.assertEqual("2024-06-11T15:30:00", video.taken_at("C:/x/20240611_153000.mp4"))
        self.assertIsNone(video.taken_at("C:/x/VID-20240611-WA0003.mp4"))   # the day it was sent, no time
        made = datetime(2023, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
        seconds = int((made - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
        header = struct.pack(">I4s", 108, b"mvhd") + struct.pack(">II", 0, seconds) + bytes(92)
        with open(self.path("clip.mp4"), "wb") as f:
            f.write(struct.pack(">I4s", 16, b"ftyp") + bytes(8) + struct.pack(">I4s", 8 + len(header), b"moov") + header)
        self.assertEqual(made.astimezone().replace(tzinfo=None).isoformat(), video.taken_at(self.path("clip.mp4")))

    def test_length_in_words(self):
        self.assertEqual(["0:07", "12:30", "1:02:03"], [video.length_text(s) for s in (7.2, 750, 3723)])

    def test_scan_finds_copies_and_keeps_the_larger(self):
        _write(self.path("VID_20240611_153000.mp4"), size=(640, 480))
        _write(self.path("sent by whatsapp.mp4"))                       # the same, smaller
        _write(self.path("other.mp4"), seed=2)
        cv2.imwrite(self.path("photo.jpg"), _scene(102, (640, 480)))    # looks just like a frame of the first
        self.assertEqual(["photo.jpg"], [os.path.basename(f) for f in collect_files(self.folder)])
        result = analyze(collect_files(self.folder, with_videos=True), AnalysisOptions(face_detection_enabled=False))
        by_name = {p.filename: p for p in result.photos}
        original, copy = by_name["VID_20240611_153000.mp4"], by_name["sent by whatsapp.mp4"]
        self.assertEqual("2024-06-11T15:30:00", original.exif_datetime)
        self.assertEqual(original.cluster_id, copy.cluster_id)
        self.assertEqual(3, len({p.cluster_id for p in result.photos}))
        self.assertEqual((Verdict.KEEP, Verdict.ARCHIVE), (original.verdict, copy.verdict))
        chosen = suggest(result.photos)
        self.assertEqual("Smaller copy of a video", chosen[copy.id].reason)
        self.assertEqual(original.id, chosen[copy.id].better_photo_id)
        self.assertEqual(Verdict.KEEP, chosen[by_name["other.mp4"].id].verdict)

        store = SessionStore(self.path("s.db"))
        self.addCleanup(store.close)
        store.create_session("s", self.folder)
        store.insert_photos_batch("s", result.photos)
        store.update_photos_batch(result.photos)
        saved = {p.id: p for p in store.get_photos_by_session("s")}
        self.assertEqual((original.duration, original.still_at),
                         (saved[original.id].duration, saved[original.id].still_at))
        self.assertTrue(os.path.isfile(ThumbnailCache(self.path("t")).generate_thumbnail(original)))

    def test_same_length_but_another_scene_is_no_copy(self):
        for seed in (1, 2, 3):
            _write(self.path(f"{seed}.mp4"), seed=seed)
        result = analyze(collect_files(self.folder, with_videos=True), AnalysisOptions(face_detection_enabled=False))
        self.assertEqual(3, len(result.clusters))


class FacesInVideoTests(unittest.TestCase):
    def _look(self, people):
        """What is found in one frame: (print, eyes open) of each person."""
        eye = np.eye(128, dtype=np.float32)
        return {
            "face_count": len(people), "eyes_open": min([e for _, e in people], default=0.0), "smile": 0.5,
            "subject_isolation": 1.0, "expression_naturalness": 1.0, "head_pose_frontal": 0.5, "face_sharpness": 100.0,
            "faces": tuple(Face(0.1 * i, 0.1, 0.1, 0.1, True, 100.0) for i, _ in people),
            "face_prints": np.array([eye[i] for i, _ in people], np.float32).tobytes()}

    def _analyze(self, frames, with_prints=True):
        looks = iter([self._look(people) for people in frames])
        picture = np.full((100, 100, 3), 120, np.uint8)
        with patch("app.core.faces.video.frames", return_value=[(i, float(i), picture) for i in range(len(frames))]), \
                patch("app.core.faces._analyze_picture", side_effect=lambda *_: next(looks)):
            return faces.analyze_photo("C:/x/v.mp4", with_prints)

    def test_everybody_seen_in_any_frame_counts_once(self):
        found = self._analyze([[(1, 0.2)], [(1, 0.9)], [(2, 0.5), (1, 0.1)]])
        self.assertEqual(1.0, found["still_at"])        # her eyes are open there
        self.assertEqual([1.0, 2.0], [face.at for face in found["faces"]])
        self.assertEqual(2 * 128 * 4, len(found["face_prints"]))
        photo = Photo("v", "C:/x/v.mp4", "v.mp4", 1, faces=found["faces"], still_at=found["still_at"])
        self.assertEqual(1, len(face_marks(photo)))     # only who is in the picture shown

    def test_prints_are_not_kept_unless_asked_for(self):
        with patch("app.core.faces.can_match_faces", return_value=True):
            self.assertEqual(b"", self._analyze([[(1, 0.9)]], with_prints=False)["face_prints"])


class DecidingTests(unittest.TestCase):
    def test_only_what_shows_nothing_is_set_aside(self):
        videos = [_video("good"), _video("sunset", sharpness=6.0), _video("night", brightness=46.0),
                  _video("pocket", brightness=4.0), _video("slip", duration=0.8), _video("broken", sharpness=0.0, brightness=0.0)]
        for amount in Amount:
            found = suggest(videos, amount)
            self.assertEqual(["Video"] * 3, [found[i].reason for i in ("good", "sunset", "night")])
            self.assertEqual((Verdict.ARCHIVE, "Too dark", True),
                             (found["pocket"].verdict, found["pocket"].reason, found["pocket"].check))
            self.assertEqual("Too short, probably an accident", found["slip"].reason)
            self.assertEqual(Verdict.REVIEW, found["broken"].verdict)

    def test_exact_copy(self):
        found = suggest([_video("a", sha256="same", group="g"), _video("b", sha256="same", group="g")])
        self.assertEqual((Verdict.KEEP, "Exact copy"), (found["a"].verdict, found["b"].reason))

    def test_only_family(self):
        videos = [_video("mum"), _video("maybe"), _video("strangers")]
        found = suggest(videos, family={"mum": FamilyMatch(True), "maybe": FamilyMatch(False)})
        self.assertEqual((Verdict.KEEP, "Video"), (found["mum"].verdict, found["mum"].reason))
        self.assertTrue(found["maybe"].check)
        self.assertEqual((Verdict.ARCHIVE, NOT_FAMILY), (found["strangers"].verdict, found["strangers"].reason))

    def test_somebody_unknown_on_a_family_outing_is_asked_about(self):
        when, somebody = "2026-11-30T10:00:00", (Face(0.1, 0.1, 0.1, 0.1, True),)
        videos = [_video("mum", event_id="trip", exif_datetime=when), _video("from behind", event_id="trip", faces=somebody),
                  _video("sunset", event_id="trip"), _video("elsewhere", event_id="party", faces=somebody)]
        found = suggest(videos, family={"mum": FamilyMatch(True)})
        self.assertEqual((Verdict.ARCHIVE, PERHAPS_FAMILY, True),
                         (found["from behind"].verdict, found["from behind"].reason, found["from behind"].check))
        self.assertEqual([NOT_FAMILY] * 2, [found[i].reason for i in ("sunset", "elsewhere")])

    def test_what_was_filmed_within_minutes_of_the_family_is_asked_about(self):
        videos = [_video("mum", event_id="trip", exif_datetime="2026-11-30T10:00:00"),
                  _video("before", event_id="trip", exif_datetime="2026-11-30T09:55:30"),
                  _video("after", event_id="trip", exif_datetime="2026-11-30T10:04:30"),
                  _video("dark", event_id="trip", exif_datetime="2026-11-30T10:01:00", brightness=4.0),
                  _video("later", event_id="trip", exif_datetime="2026-11-30T10:06:00"),
                  _video("no date", event_id="trip")]
        found = suggest(videos, family={"mum": FamilyMatch(True)})
        for name in ("before", "after"):
            self.assertEqual((Verdict.ARCHIVE, NEAR_FAMILY, True), (found[name].verdict, found[name].reason, found[name].check))
        self.assertEqual([NOT_FAMILY] * 3, [found[i].reason for i in ("dark", "later", "no date")])

    def test_a_short_video_of_the_family_is_no_accident(self):
        videos = [_video("mum", duration=1.2), _video("maybe", duration=1.2), _video("pocket", duration=1.2, brightness=4.0)]
        found = suggest(videos, family={"mum": FamilyMatch(True), "maybe": FamilyMatch(False), "pocket": FamilyMatch(True)})
        self.assertEqual((Verdict.KEEP, "Video", False), (found["mum"].verdict, found["mum"].reason, found["mum"].check))
        self.assertEqual([(Verdict.ARCHIVE, True)] * 2, [(found[i].verdict, found[i].check) for i in ("maybe", "pocket")])

    def test_what_the_phone_had_in_its_trash_is_not_kept_unasked(self):
        good = _video("good")
        for name in (".trashed-1797532391-VID_20261010_200516.mp4", ".trashed-1797532391-IMG_20261010_200516.jpg"):
            old = replace(_video("old", quality_score=0.9), filepath=f"C:/x/{name}", filename=name)
            for family in (None, {"good": FamilyMatch(True), "old": FamilyMatch(True)}):
                found = suggest([good, old], family=family)
                self.assertEqual((Verdict.ARCHIVE, True), (found["old"].verdict, found["old"].check))
                self.assertIn("Deleted on the phone before", found["old"].reason)
                self.assertEqual(Verdict.KEEP, found["good"].verdict)

    def test_long_videos_are_searched_for_people_more_often(self):
        self.assertEqual([8, 8, 8, 15, 24, 24], [video.frames_for_people(s) for s in (0.0, 5.0, 32.0, 60.0, 96.0, 3600.0)])

    def test_a_video_never_replaces_a_photo(self):
        photo = Photo("p", "C:/x/p.jpg", "p.jpg", 1, phash="0" * 16, sharpness=50, brightness=120, quality_score=0.4,
                      cluster_id="p", exif_datetime="2026-11-30T10:00:00")
        clip = _video("v", phash="0" * 16, quality_score=0.9, exif_datetime="2026-11-30T10:00:01")
        found = suggest([photo, clip])
        self.assertEqual({Verdict.KEEP}, {s.verdict for s in found.values()})


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.path = os.path.join(self._folder.name, "clip.mp4")
        _write(self.path)
        self.clip = Photo("v", self.path, "clip.mp4", 1, sharpness=50, brightness=120, quality_score=0.5,
                          duration=4.0, still_at=1.0, cluster_id="v")

    def test_the_viewer_plays_it_and_lets_go_of_the_file(self):
        viewer = PhotoViewer([self.clip])
        self.addCleanup(viewer.deleteLater)
        self.assertFalse(viewer._play_btn.isHidden())
        self.assertIn("Video, 0:04", viewer._title.text())
        viewer._play()
        self.assertTrue(viewer._is_playing())
        self.assertTrue(viewer._play_btn.isHidden())
        viewer.done(0)
        self.assertFalse(viewer._is_playing())
        QThreadPool.globalInstance().waitForDone()          # its picture may still be loading
        os.rename(self.path, self.path + ".moved.mp4")      # fails on Windows while it is open

    def test_the_final_check_speaks_of_videos(self):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        photo = Photo("p", "C:/x/p.jpg", "p.jpg", 1, sharpness=50, brightness=120, quality_score=0.5, cluster_id="p")
        view.load([self.clip, photo], [], Amount.BALANCED, can_undo=False)
        self.assertEqual("Keeping 2 of 2 photos and videos", view._headline.text())
        view.resize(900, 700)
        view.grab()     # draws the tile with its length
        view.load([photo], [], Amount.BALANCED, can_undo=False)
        self.assertEqual("Keeping 1 of 1 photo", view._headline.text())

    def test_the_start_screen_counts_them_and_can_leave_them(self):
        worker, found = _FolderCountWorker(self._folder.name), []
        worker.videos.connect(lambda *counts: found.append(counts))
        worker.counted.connect(found.append)
        worker.run()
        self.assertEqual([(1, 0, 0), 0], found)
        view = SetupView()
        self.addCleanup(view.deleteLater)
        changes = []
        view.with_videos_changed.connect(changes.append)
        view._on_online_only(10, 2_000)
        view._on_videos(3, 2, 5_000)
        view._on_count_done(12)
        self.assertIn("12 photos and 3 videos found. 12 of them", view._count_label.text())
        view._videos_box.setChecked(False)
        self.assertEqual([False], changes)
        self.assertIn("The videos will stay where they are. 10 of them", view._count_label.text())
        view._on_count_done(0)
        self.assertFalse(view._scan_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
