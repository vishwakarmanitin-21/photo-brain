"""FEAT-19: a new scan only looks at new photos, and keeps what the user decided."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests import private_profile  # noqa: F401  (never the user's real family)

import numpy as np
from PIL import Image
from PySide6.QtWidgets import QApplication, QMessageBox

import app.core.scanner as scanner
from app.core.findings import ANALYSIS_VERSION, FACES, LOOK, FileNote, Findings, Notes, carry_decisions
from app.core.known_people import erase_prints
from app.core.models import ApplyLogEntry, Cluster, Face, Photo, SessionStatus, Verdict
from app.core.session_store import SessionStore
from app.ui.main_window import MainWindow
from app.util.paths import get_db_path
from app.workers.scan_worker import ScanWorker

# What decides the results of a scan. If one of these changes, say whether a scan would
# now find something else in a photo looked at before: then raise ANALYSIS_VERSION. Either
# way put the new fingerprint here (the failing test prints it).
_DECIDES = ("clutter.py", "faces.py", "hashing.py", "scoring.py", "sharpness.py", "video.py")
_FINGERPRINT = (1, "67e5916ae369bf94")


def _fingerprint() -> str:
    folder, digest = os.path.dirname(scanner.__file__), hashlib.sha256()
    for name in _DECIDES:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            digest.update(f.read().encode("utf-8"))
    return digest.hexdigest()[:16]


def _picture(path, seed):
    noise = np.random.default_rng(seed).integers(0, 255, (60, 90, 3), np.uint8)
    Image.fromarray(noise).resize((360, 240), Image.Resampling.BICUBIC).save(path, quality=92)


def _photo(pid, sha, path=None, verdict=Verdict.REVIEW, override=False, cluster="c") -> Photo:
    return Photo(id=pid, filepath=path or f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1, sha256=sha,
                 verdict=verdict, user_override=override, cluster_id=cluster)


class FindingsTests(unittest.TestCase):
    def test_the_version_follows_the_code_that_decides(self):
        self.assertEqual(_FINGERPRINT, (ANALYSIS_VERSION, _fingerprint()),
                         "The code that judges photos changed: see the note above _DECIDES.")

    def test_everything_comes_back_as_it_was(self):
        face = Face(0.1, 0.2, 0.3, 0.4, True, 12.5, 0.9, None, 0.7, 1.5)
        stored = []
        findings = Findings(save=stored.append)
        findings.note_file("a", FileNote(10, 99, "sha"))
        findings.note("sha", LOOK, {"phash": "ff", "other_hashes": ("aa", "bb"), "sharpness": 3.5})
        findings.note("sha", FACES, {"faces": (face,), "face_count": 1, "face_prints": b"1234"})
        findings.note_date("a", None)
        findings.save()
        self.assertNotIn("face_prints", "".join(stored[0].findings.values()))      # kept apart, to erase them
        again = Findings(stored[0])
        self.assertEqual("sha", again.content_of("a", 10, 99))
        self.assertIsNone(again.content_of("a", 11, 99))
        self.assertIsNone(again.content_of("a", 10, 98))
        self.assertEqual(("aa", "bb"), again.recall("sha", LOOK)["other_hashes"])
        self.assertEqual(((face,), b"1234"), tuple(again.recall("sha", FACES)[k] for k in ("faces", "face_prints")))
        self.assertEqual("", again.date_of("a"))

    def test_other_settings_or_broken_face_tools_mean_looking_again(self):
        stored = []
        first = Findings(save=stored.append, face_settings="0.5")
        first.note("sha", FACES, {"face_count": 0})
        first.save()
        self.assertIsNotNone(Findings(stored[0], face_settings="0.5").recall("sha", FACES))
        self.assertIsNone(Findings(stored[0], face_settings="0.7").recall("sha", FACES))
        broken = Findings(face_settings="0.5", remember_faces=False)
        broken.note("sha", FACES, {"face_count": 0})
        self.assertIsNone(broken.recall("sha", FACES))

    def test_decisions_follow_the_photo(self):
        keep, aside = Verdict.KEEP, Verdict.ARCHIVE
        before = [_photo("a", "1", verdict=keep, override=True), _photo("b", "2", verdict=aside, override=True),
                  _photo("c", "3", verdict=aside), _photo("d1", "4", verdict=keep, override=True),
                  _photo("d2", "4", verdict=aside, override=True), _photo("s", "5", verdict=keep, override=True, cluster="sorted")]
        now = [_photo("n1", "1", "C:/x/a.jpg"), _photo("n2", "2", "C:/x/renamed.jpg"), _photo("n3", "3", "C:/x/c.jpg"),
               _photo("n4", "4", "C:/x/d1.jpg"), _photo("n5", "4", "C:/x/d2.jpg"), _photo("n6", "5", "C:/x/s.jpg"),
               _photo("n7", "9", "C:/x/new.jpg")]
        clusters = [Cluster("c", "c", keep_count=9)]
        self.assertEqual(4, carry_decisions(before, {"sorted"}, now, clusters, {"c": now}))
        self.assertEqual([keep, aside, None, keep, aside, None, None], [p.verdict if p.user_override else None for p in now])
        self.assertEqual((2, 2), (clusters[0].keep_count, clusters[0].delete_count))


class ScanAgainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        for n in range(4):
            _picture(os.path.join(self.folder, f"{n}.jpg"), n)
        self.store = SessionStore(get_db_path(self.folder))
        self.addCleanup(self.store.close)

    def _scan(self, session, cancel_after=None):
        """Scan as the app does, in this thread. Returns the names looked at, for focus and for faces."""
        looked, faces = [], []
        real_look, real_faces = scanner._look_at, scanner.analyze_photo
        self.store.create_session(session, self.folder)
        worker = ScanWorker(self.folder, self.store, session)
        errors = []
        worker.scan_error.connect(errors.append)

        def look(path):
            looked.append(os.path.basename(path))
            return real_look(path)

        def find(path, *more):
            faces.append(os.path.basename(path))
            if cancel_after is not None and len(faces) >= cancel_after:
                worker.cancel()
            return real_faces(path, *more)

        with patch.object(scanner, "_look_at", look), patch.object(scanner, "analyze_photo", find):
            worker.run()
        self.assertEqual([], errors)
        return sorted(looked), sorted(faces)

    def _results(self):
        session = self.store.get_session()
        return [(p.filename, p.sha256, p.phash, p.sharpness, p.quality_score, p.faces, p.exif_datetime, p.verdict, p.clutter)
                for p in self.store.get_photos_by_session(session.id)]

    def test_only_the_new_photo_is_looked_at_and_the_result_is_the_same(self):
        everything = [f"{n}.jpg" for n in range(4)]
        self.assertEqual((everything, everything), self._scan("one"))
        first = self._results()
        self.assertEqual(([], []), self._scan("two"))
        self.assertEqual(first, self._results())
        self.assertEqual([], self.store.get_other_sessions("two"))
        _picture(os.path.join(self.folder, "9.jpg"), 9)
        _picture(os.path.join(self.folder, "2.jpg"), 22)        # edited
        os.rename(os.path.join(self.folder, "0.jpg"), os.path.join(self.folder, "0 renamed.jpg"))
        self.assertEqual((["2.jpg", "9.jpg"],) * 2, self._scan("three"))
        self.assertEqual(5, len(self._results()))
        self.assertEqual(5, len(self.store.load_notes().files))      # nothing about files that are gone
        self.assertEqual(10, len(self.store.load_notes().findings))

    def test_decisions_stay_and_a_stopped_scan_loses_nothing(self):
        self._scan("one")
        photo = self.store.get_photos_by_session("one")[1]
        self.store.update_photo_verdict(photo.id, Verdict.DELETE)
        self.store.update_session_status("one", SessionStatus.REVIEWING)
        for n in range(10, 40):
            _picture(os.path.join(self.folder, f"{n}.jpg"), n)
        with patch.object(scanner, "face_worker_count", return_value=1):
            _, before_stop = self._scan("two", cancel_after=12)
            self.assertEqual("one", self.store.get_session().id)        # as if it had never been started
            self.assertEqual(4, len(self.store.get_photos_by_session("one")))
            looked, faces = self._scan("three")
        self.assertEqual([], looked)
        self.assertTrue(18 <= len(faces) <= 20, len(faces))
        decided = [p for p in self.store.get_photos_by_session("three") if p.user_override]
        self.assertEqual([(photo.filepath, Verdict.DELETE)], [(p.filepath, p.verdict) for p in decided])

    def test_a_failure_is_not_remembered(self):
        with patch("app.core.faces.find_faces", side_effect=RuntimeError("no")):
            self._scan("one")
        self.assertEqual(([], [f"{n}.jpg" for n in range(4)]), self._scan("two"))

    def test_forgetting_faces_erases_what_scans_remember(self):
        self.store.save_notes(Notes({}, {}, {"sha": b"private-print"}))
        self.store.close()
        erase_prints(self.store.db_path)
        with sqlite3.connect(self.store.db_path) as conn:
            self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM known_prints").fetchone()[0])
        conn.close()
        for ending in ("", "-wal"):
            if os.path.isfile(self.store.db_path + ending):
                with open(self.store.db_path + ending, "rb") as f:
                    self.assertNotIn(b"private-print", f.read())

    def test_an_older_database_gets_the_new_tables(self):
        self.store.close()
        conn = sqlite3.connect(self.store.db_path)
        for table in ("file_notes", "findings", "known_prints"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version=13")
        conn.commit()
        conn.close()
        store = SessionStore(self.store.db_path)
        self.addCleanup(store.close)
        self.assertFalse(store.load_notes())


class AskBeforeScanTests(unittest.TestCase):
    """The question before a new scan: only when sorted photos could no longer be put back."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _start(self, sorted_before, answer=QMessageBox.No, status=SessionStatus.REVIEWING):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        store = SessionStore(get_db_path(folder))
        store.create_session("before", folder)
        store.insert_photos_batch("before", [_photo("p", "1", verdict=Verdict.DELETE, override=True)])
        store.update_session_status("before", status)
        if sorted_before:
            store.insert_apply_log_batch("before", [ApplyLogEntry("p", "a", "b", "KEEP", "none", "03_KEEP", "c", "now")])
        store.close()
        window = MainWindow()
        with patch("app.ui.main_window.setup_logging"), patch("app.ui.main_window.ScanWorker") as worker, \
                patch("app.ui.main_window.QMessageBox.warning", return_value=answer) as asked:
            window._start_scan(folder)
            started = worker.called
            window.scan_worker = None
            window.scan_view.stop_timer()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.store.close)
        return asked, started, window

    def test_no_question_when_nothing_is_lost(self):
        asked, started, _ = self._start(sorted_before=False)
        self.assertEqual((False, True), (asked.called, started))

    def test_no_leaves_everything_as_it_was(self):
        asked, started, window = self._start(sorted_before=True)
        self.assertIn("no longer put them back", asked.call_args.args[2])
        self.assertFalse(started)
        self.assertEqual("before", window.store.get_session().id)

    def test_what_a_power_cut_left_is_cleared(self):
        asked, started, window = self._start(sorted_before=False, status=SessionStatus.SCANNING)
        self.assertEqual((False, True), (asked.called, started))
        self.assertEqual([], window.store.get_other_sessions(window.session_id))


if __name__ == "__main__":
    unittest.main()
