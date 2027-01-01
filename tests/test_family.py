"""My family: tell people apart, remember them, and keep the photos they look good in
(FEAT-08, RANK-11). The people here are made of random numbers, never of real faces."""
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from tests import private_profile  # noqa: F401  (never the user's real family)
from app.core import faces, family, people
from app.core.auto_shortlist import NOT_FAMILY, Amount, suggest
from app.core.family import FamilyMatch, FolderPeople, judge_family_face, judge_family_photo
from app.core.known_people import KnownPeople, KnownPerson
from app.core.models import Cluster, Face, Photo, Verdict
from app.core.session_store import SessionStore
from app.ui.people_dialog import PeopleDialog
from tests.drawn_faces import draw_people

START = datetime(2026, 11, 30, 10, 0, 0)
FAR_LOOKS = ["ffffffff00000000", "00000000ffffffff", "ffff0000ffff0000", "0f0f0f0f0f0f0f0f", "ff00ff00ff00ff00"]
GOOD = Face(0.4, 0.2, 0.15, 0.2, True, 150.0, 0.95, 0.6, 0.9)


class Crowd:
    """Made-up people: each has a direction, each of their faces a little noise around it."""

    def __init__(self, seed=3):
        self._rng = np.random.default_rng(seed)
        self._directions = {}
        self.photos, self.prints = [], {}

    def face(self, name, noise=0.045):
        base = self._directions.setdefault(name, people.unit(self._rng.normal(size=128)))
        return people.unit(base + self._rng.normal(scale=noise, size=128)).astype(np.float32)

    def between(self, one, other, share):
        """Somebody who looks partly like `one`."""
        self._directions[other] = people.unit(
            share * self._directions[one] + np.sqrt(1 - share ** 2) * people.unit(self._rng.normal(size=128)))

    def add(self, *names, at=None, face=GOOD, score=0.7, **kw):
        n = len(self.photos)
        when = START + timedelta(seconds=at if at is not None else 1000 * n)
        fields = dict(sharpness=150.0, brightness=128.0, face_sharpness=120.0, eyes_open_score=0.9,
                      phash=FAR_LOOKS[n % 5], cluster_id=f"c{n}", event_id="e", sha256=f"s{n}")
        fields.update(kw)
        photo = Photo(id=f"p{n}", filepath=f"C:/x/p{n}.jpg", filename=f"p{n}.jpg", file_size=1,
                      quality_score=score, face_count=len(names), faces=tuple(
                          Face(face.x + 0.001 * k, *[getattr(face, f) for f in (
                              "y", "width", "height", "main", "sharpness", "eyes_open", "smile", "frontal")])
                          for k in range(len(names))),
                      exif_datetime=when.isoformat(), **fields)
        self.photos.append(photo)
        self.prints[photo.id] = b"".join(self.face(name).tobytes() for name in names)
        return photo

    def look(self, known=()):
        return FolderPeople(self.photos, self.prints, known)


def _party():
    """Mum in 4 photos (twice with Dad), Dad in 3, guests in the rest."""
    crowd = Crowd()
    for names in (("mum", "g1"), ("mum", "dad"), ("mum", "dad", "g2"), ("mum",), ("dad", "g3"),
                  ("g1", "g2"), ("g1", "g3"), ("g2", "g3"), ("g1",), ("g4", "g5")):
        crowd.add(*names)
    return crowd


def _person_in(found: FolderPeople, *photo_ids) -> int:
    return next(p.number for p in found.people if set(p.photo_ids) == set(photo_ids))


class TellingApartTests(unittest.TestCase):
    def test_each_person_becomes_one_group(self):
        found = _party().look()
        self.assertEqual(
            {("p0", "p1", "p2", "p3"), ("p1", "p2", "p4"), ("p0", "p5", "p6", "p8"),
             ("p2", "p5", "p7"), ("p4", "p6", "p7"), ("p9",)},
            {p.photo_ids for p in found.people})
        self.assertEqual(7, len(found.people))

    def test_two_people_side_by_side_are_never_one_person(self):
        crowd = Crowd()
        crowd.face("twin")
        crowd.between("twin", "other twin", 0.75)
        for _ in range(6):
            crowd.add("twin", "other twin")
        self.assertEqual([6, 6], [len(p.photo_ids) for p in crowd.look().people])

    def test_a_folder_of_one_child_keeps_the_child(self):
        # What all faces share is removed; here that is the child's own face.
        crowd = Crowd()
        for _ in range(30):
            crowd.add("child")
        found = crowd.look()
        self.assertEqual([30], [len(p.photo_ids) for p in found.people])
        self.assertEqual(30, sum(m.sure for m in found.matches({found.people[0].number}).values()))

    def test_same_photos_same_answer(self):
        self.assertEqual([p.photo_ids for p in _party().look().people], [p.photo_ids for p in _party().look().people])

    def test_no_faces_and_undescribed_faces(self):
        crowd = Crowd()
        crowd.add()
        crowd.add("mum")
        crowd.prints["p1"] = bytes(512)     # zeros: could not be described
        self.assertEqual([], crowd.look().people)
        self.assertEqual({}, crowd.look().matches({1}))


class WhichPhotosTests(unittest.TestCase):
    def test_family_photos_and_nobody_elses(self):
        crowd = _party()
        found = crowd.look()
        matches = found.matches({_person_in(found, "p0", "p1", "p2", "p3")})
        self.assertEqual({"p0", "p1", "p2", "p3"}, set(matches))
        self.assertTrue(all(m.sure and len(m.faces) == 1 for m in matches.values()))

    def test_a_shot_moments_later_may_have_them_too(self):
        crowd = _party()
        crowd.add(at=5, phash=FAR_LOOKS[0])                 # like p0, 5 s later, nobody found
        crowd.add(at=6, phash=FAR_LOOKS[1])                 # another scene
        crowd.add(at=60, phash=FAR_LOOKS[0])                # too late
        found = crowd.look()
        matches = found.matches({_person_in(found, "p0", "p1", "p2", "p3")})
        self.assertEqual(FamilyMatch(False), matches["p10"])
        self.assertNotIn("p11", matches)
        self.assertNotIn("p12", matches)

    def test_an_unknown_face_among_mostly_family_may_be_theirs(self):
        for guests, expected in ((1, True), (6, False)):        # at home, and at a party
            crowd = Crowd()
            for n in range(4):
                crowd.add("mum", at=100_000 + 60 * n)
            for n in range(guests):
                crowd.add(f"g{n}", at=100_030 + 10 * n)
            unknown = crowd.add("turned away", at=100_200)
            later = crowd.add("a stranger", at=100_900)
            view = crowd.add(at=100_100, phash=FAR_LOOKS[4])
            looked = crowd.look()
            mum = {p.number for p in looked.people if len(p.photo_ids) >= 4}
            found = looked.matches(mum)
            self.assertEqual(expected, unknown.id in found, f"{guests} guests")
            self.assertFalse(found[unknown.id].sure if expected else False)
            self.assertNotIn(later.id, found)
            self.assertNotIn(view.id, found)        # nobody in it and another scene

    def test_somebody_fairly_like_family_is_not_ruled_out(self):
        crowd = _party()
        crowd.between("mum", "side-on", 0.55)
        crowd.add("side-on")
        found = crowd.look()
        mum = _person_in(found, "p0", "p1", "p2", "p3")
        self.assertFalse(found.matches({mum})["p10"].sure)

    def test_look_alikes_are_offered_unless_seen_together(self):
        crowd = _party()
        crowd.between("mum", "side-on", 0.6)
        crowd.between("mum", "sister", 0.6)
        crowd.add("side-on")
        crowd.add("side-on")
        for _ in range(3):
            crowd.add("mum", "sister")
        found = crowd.look()
        mum = next(p.number for p in found.people if "p3" in p.photo_ids)
        self.assertIn(_person_in(found, "p10", "p11"), found.look_alikes({mum}))
        self.assertNotIn(_person_in(found, "p12", "p13", "p14"), found.look_alikes({mum}))


class SamePersonLooksDifferentTests(unittest.TestCase):
    """Side-on or in sunglasses somebody becomes a second person. If the two are never
    in one photo, the user is asked; a relative, as alike, stands beside them."""

    def setUp(self):
        # Made-up faces vary less than real ones: this alike, they are still two people.
        limit = patch.object(family, "_SAME_PERSON", 0.30)
        limit.start()
        self.addCleanup(limit.stop)

    def _crowd(self, together):
        crowd = Crowd()
        for _ in range(4):
            crowd.add("dad")
        crowd.between("dad", "alike", 0.54)
        for k in range(4):
            crowd.add("alike", *(["dad"] if k < together else []))
        crowd.add("guest")
        return crowd

    def test_never_together_is_shown_for_a_check(self):
        crowd = self._crowd(together=0)
        found = crowd.look()
        dad, alike = _person_in(found, "p0", "p1", "p2", "p3"), _person_in(found, "p4", "p5", "p6", "p7")
        self.assertNotEqual(dad, alike)
        matches = found.matches({dad})
        self.assertEqual({"p0": True, "p1": True, "p2": True, "p3": True,
                          "p4": False, "p5": False, "p6": False, "p7": False},
                         {i: m.sure for i, m in matches.items()})
        self.assertTrue(all(matches[i].faces for i in ("p4", "p5", "p6", "p7")))

    def test_a_relative_seen_together_is_somebody_else(self):
        found = self._crowd(together=2).look()
        dad = _person_in(found, "p0", "p1", "p2", "p3", "p4", "p5")
        self.assertEqual({"p0", "p1", "p2", "p3", "p4", "p5"}, set(found.matches({dad})))

    def test_photos_from_other_folders_help(self):
        """Side-on here is like the examples from elsewhere, not like the few faces here."""
        crowd = Crowd()
        front = [crowd.face("dad") for _ in range(4)]
        crowd.between("dad", "side", 0.5)
        crowd.between("side", "younger", 0.75)
        for _ in range(3):
            crowd.add("dad")
        for _ in range(3):
            crowd.add("younger")
        crowd.add("guest")
        with tempfile.TemporaryDirectory() as folder:
            store = KnownPeople(os.path.join(folder, "people.db"))
            store.save([], [KnownPerson(0, True, np.array(front + [crowd.face("side") for _ in range(4)]))])
            found = crowd.look(store.everyone())
            matches = found.matches({_person_in(found, "p0", "p1", "p2")})
        self.assertEqual([False] * 3, [matches[i].sure for i in ("p3", "p4", "p5")])
        self.assertNotIn("p6", matches)

    def test_somebody_no_longer_in_the_folder_is_ignored(self):
        found = _party().look()
        self.assertEqual({}, found.matches({987}))


class RememberingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.known = KnownPeople(os.path.join(temp.name, "profile", "people.db"))

    def test_nothing_is_written_before_it_is_asked_for(self):
        self.assertEqual([], self.known.everyone())
        self.assertFalse(self.known.has_family())
        self.assertEqual([], self.known.forget_everything())
        self.assertFalse(os.path.exists(os.path.join(self.folder, "profile")))

    def test_family_is_recognised_in_the_next_folder(self):
        crowd = _party()
        found = crowd.look()
        self.known.save(*found.learn({_person_in(found, "p0", "p1", "p2", "p3")}))
        self.assertTrue(self.known.has_family())

        crowd.photos, crowd.prints = [], {}         # another day, the same people
        for names in (("g7", "mum"), ("g7",), ("g8", "g9"), ("mum",), ("g1", "g8")):
            crowd.add(*names)
        found = crowd.look(self.known.everyone())
        self.assertEqual({_person_in(found, "p0", "p3")}, found.family())

    def test_unticking_is_remembered(self):
        crowd = _party()
        found = crowd.look()
        mum, dad = _person_in(found, "p0", "p1", "p2", "p3"), _person_in(found, "p1", "p2", "p4")
        self.known.save(*found.learn({mum, dad}))
        found = crowd.look(self.known.everyone())
        self.assertEqual({mum, dad}, found.family())
        self.known.save(*found.learn({mum}))
        found.use(self.known.everyone())
        self.assertEqual({mum}, found.family())
        self.assertEqual({mum}, crowd.look(self.known.everyone()).family())
        self.assertEqual(1, len(self.known.everyone()))         # dad is forgotten, not kept as a stranger

    def test_a_double_that_is_not_family_stays_off_and_family_stays_known(self):
        crowd = _party()
        found = crowd.look()
        self.known.save(*found.learn({_person_in(found, "p0", "p1", "p2", "p3")}))
        crowd.between("mum", "double", 0.7)
        crowd.photos, crowd.prints = [], {}
        for names in (("double", "g1"), ("double",), ("g2", "g3"), ("double",)):
            crowd.add(*names)
        found = crowd.look(self.known.everyone())
        double = _person_in(found, "p0", "p1", "p3")
        self.assertEqual({double}, found.family())              # taken for mum at first
        self.known.save(*found.learn(set()))
        self.assertEqual(set(), crowd.look(self.known.everyone()).family())
        crowd.photos, crowd.prints = [], {}
        crowd.add("mum"), crowd.add("mum"), crowd.add("double")
        found = crowd.look(self.known.everyone())
        self.assertIn("p0", {i for p in found.people if p.is_family for i in p.photo_ids})

    def test_whoever_stands_beside_her_is_not_her(self):
        crowd = _party()
        found = crowd.look()
        self.known.save(*found.learn({_person_in(found, "p0", "p1", "p2", "p3")}))
        crowd.between("mum", "sister", 0.7)
        crowd.photos, crowd.prints = [], {}
        for names in (("sister", "g1"), ("sister",), ("g2", "g3"), ("mum", "sister"), ("mum", "sister"), ("mum",)):
            crowd.add(*names)
        found = crowd.look(self.known.everyone())
        self.assertEqual({_person_in(found, "p3", "p4", "p5")}, found.family())

    def test_choosing_again_doesnt_pile_up_copies(self):
        crowd = _party()
        found = crowd.look()
        mum = _person_in(found, "p0", "p1", "p2", "p3")
        for _ in range(3):
            self.known.save(*found.learn({mum}))
            found.use(self.known.everyone())
        self.assertEqual([4], [len(p.examples) for p in self.known.everyone()])

    def test_forgetting_erases_every_folder(self):
        crowd = _party()
        self.known.save(*crowd.look().learn({0}))
        folders = [os.path.join(self.folder, name) for name in ("here", "unplugged")]
        for folder in folders:
            self.known.remember_folder(folder)
        os.makedirs(os.path.join(folders[0], ".photobrain"))
        db = os.path.join(folders[0], ".photobrain", "session.db")
        store = SessionStore(db)
        self.addCleanup(store.close)
        store.create_session("s", folders[0])
        store.insert_photos_batch("s", crowd.photos)
        store.save_face_prints("s", crowd.prints)
        secret = crowd.prints["p0"][:64]

        self.assertEqual([os.path.normpath(folders[1])], self.known.forget_everything())
        self.assertEqual({}, store.get_face_prints("s"))
        self.assertEqual(len(crowd.photos), len(store.get_photos_by_session("s")))      # the rest stays
        store.close()
        for root, _, names in os.walk(self.folder):
            for name in names:
                with open(os.path.join(root, name), "rb") as f:
                    self.assertNotIn(secret, f.read(), name)
        self.assertEqual([], self.known.everyone())


class PrintStorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.path = os.path.join(temp.name, "session.db")

    def _store(self, crowd):
        store = SessionStore(self.path)
        self.addCleanup(store.close)
        store.create_session("s", "C:/x")
        store.insert_photos_batch("s", crowd.photos)
        store.save_face_prints("s", crowd.prints)
        return store

    def test_prints_go_with_their_photos(self):
        crowd = _party()
        store = self._store(crowd)
        self.assertEqual(crowd.prints, store.get_face_prints("s"))
        store.purge_photos("s", ["p0"])
        self.assertNotIn("p0", store.get_face_prints("s"))
        store.delete_session_data("s")
        self.assertEqual({}, store.get_face_prints("s"))

    def test_an_older_session_gets_the_table(self):
        self._store(_party()).close()
        conn = sqlite3.connect(self.path)
        conn.execute("DROP TABLE face_prints")
        conn.execute("PRAGMA user_version=10")
        conn.commit()
        conn.close()
        store = SessionStore(self.path)
        self.addCleanup(store.close)
        self.assertEqual({}, store.get_face_prints("s"))

    def test_prints_never_show_up_in_a_printed_photo(self):
        photo = Photo("p", "a", "a", 1, face_prints=b"secret")
        self.assertNotIn("secret", repr(photo))


class FamilyShortlistTests(unittest.TestCase):
    """RANK-11: a photo counts by how the family looks in it."""

    def _suggest(self, crowd, *names_in, amount=Amount.BALANCED):
        found = crowd.look()
        chosen = {_person_in(found, *ids) for ids in names_in}
        return suggest(crowd.photos, amount, found.matches(chosen))

    def test_only_family_photos_are_kept(self):
        result = self._suggest(_party(), ("p0", "p1", "p2", "p3"))
        self.assertEqual({"p0", "p1", "p2", "p3"}, {i for i, s in result.items() if s.verdict == Verdict.KEEP})
        self.assertEqual({NOT_FAMILY}, {s.reason for i, s in result.items() if i > "p3"})
        self.assertNotIn(Verdict.DELETE, {s.verdict for s in result.values()})

    def test_the_shot_where_family_looks_good_beats_the_better_photo(self):
        crowd = _party()
        small_and_soft = Face(0.4, 0.2, 0.03, 0.04, True, 25.0, 0.3, 0.0, 0.4)
        crowd.add("mum", at=90_000, face=small_and_soft, score=0.9, phash="ff00ff00ff00ff00")
        crowd.add("mum", at=90_003, face=GOOD, score=0.6, phash="ff00ff00ff00ff01")
        result = self._suggest(crowd, ("p0", "p1", "p2", "p3", "p10", "p11"))
        self.assertEqual(Verdict.KEEP, result["p11"].verdict)
        self.assertEqual("p11", result["p10"].better_photo_id)
        everyone = suggest(crowd.photos, Amount.BALANCED)
        self.assertEqual(Verdict.KEEP, everyone["p11"].verdict)     # and so it is for everyone

    def test_a_blinking_stranger_is_no_fault_a_blinking_mother_is(self):
        blink = Face(0.4, 0.2, 0.15, 0.2, True, 150.0, 0.1, 0.0, 0.9)
        photo = Photo("p", "a", "a", 1, sharpness=150.0, brightness=128.0, quality_score=0.7, face_count=2,
                      eyes_open_score=0.1, face_sharpness=120.0, faces=(GOOD, blink), cluster_id="c")
        self.assertEqual("Best of its moment", suggest([photo], Amount.BALANCED, {"p": FamilyMatch(True, (GOOD,))})["p"].reason)
        self.assertIn("Family’s eyes closed", suggest([photo], Amount.BALANCED, {"p": FamilyMatch(True, (blink,))})["p"].reason)

    def test_photos_they_may_be_in_are_kept_and_shown(self):
        photos = Crowd().add("x"), Crowd().add("y", at=5000, phash=FAR_LOOKS[1], sha256="other", cluster_id="other")
        photos[1].id = "q"
        result = suggest(photos, Amount.BALANCED, {"p0": FamilyMatch(True, (GOOD,)), "q": FamilyMatch(False)})
        self.assertEqual((Verdict.KEEP, True), (result["q"].verdict, result["q"].check))
        self.assertEqual("May be your family", result["q"].reason)

    def test_only_the_best_sets_them_aside_but_still_shows_them(self):
        photo = Crowd().add("x")
        result = suggest([photo], Amount.BEST, {photo.id: FamilyMatch(False)})[photo.id]
        self.assertEqual((Verdict.ARCHIVE, True, "May be your family"), (result.verdict, result.check, result.reason))

    def test_a_match_says_who_is_in_the_photo(self):
        elsewhere, crowd = Crowd(), Crowd()
        known = [KnownPerson(n, True, np.stack([elsewhere.face(who) for _ in range(20)]), who)
                 for n, who in enumerate(("mum", "dad"), 1)]
        crowd._directions = elsewhere._directions
        for names in (("mum", "dad"), ("mum",), ("mum",), ("dad",), ("dad",)):
            crowd.add(*names)
        found = crowd.look(known)
        matches = found.matches(found.family())
        self.assertEqual([{"mum", "dad"}, {"mum"}, {"dad"}], [set(matches[p].people) for p in ("p0", "p1", "p3")])

    def test_a_known_person_left_out_is_not_perhaps_family(self):
        elsewhere, crowd = Crowd(), Crowd()
        known = [KnownPerson(n, True, np.stack([elsewhere.face(who) for _ in range(20)]), who)
                 for n, who in enumerate(("mum", "dad"), 1)]
        crowd._directions = elsewhere._directions
        for names in (("mum", "g1"), ("mum", "g2"), ("mum",), ("dad", "g3"), ("dad", "g1"), ("dad",), ("g2", "g3")):
            crowd.add(*names)
        found = crowd.look(known)
        mum = {p.number for p in found.people if p.name == "mum"}
        self.assertEqual({"mum", "dad"}, {p.name for p in found.people if p.name})
        self.assertEqual({"p0", "p1", "p2"}, set(found.matches(mum)))

    def test_a_sure_photo_wins_over_an_unsure_one_of_the_moment(self):
        photo = Photo("p", "a", "a", 1, quality_score=0.1)
        other = Photo("q", "b", "b", 1, quality_score=0.9)
        self.assertGreater(judge_family_photo(photo, FamilyMatch(True, (GOOD,))),
                           judge_family_photo(other, FamilyMatch(False)))

    def test_what_makes_a_family_face_good(self):
        best = judge_family_face(GOOD)
        for worse in (dict(width=0.05), dict(sharpness=20.0), dict(eyes_open=0.2), dict(frontal=0.1), dict(smile=0.0)):
            fields = {f: getattr(GOOD, f) for f in GOOD.__dataclass_fields__} | worse
            self.assertLess(judge_family_face(Face(**fields)), best, worse)
        self.assertLessEqual(best, 1.0)


class PeopleDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self, crowd=None):
        crowd = crowd or _party()
        found = crowd.look()
        dialog = PeopleDialog(found, crowd.photos)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        return dialog, found

    def test_click_chooses_and_says_how_many_photos(self):
        dialog, found = self._dialog()
        mum = _person_in(found, "p0", "p1", "p2", "p3")
        self.assertFalse(dialog._ok.isEnabled())
        QTest.mouseClick(dialog._tiles[mum][0], Qt.LeftButton)
        self.assertEqual({mum}, dialog.chosen())
        self.assertTrue(dialog._ok.isEnabled())
        self.assertIn("In 4 photos", dialog._summary.text())
        QTest.mouseClick(dialog._tiles[mum][0], Qt.LeftButton)
        self.assertEqual(set(), dialog.chosen())

    def test_people_seen_once_are_tucked_away(self):
        dialog, _ = self._dialog()
        self.assertTrue(dialog._once_box.isHidden())
        self.assertIn("(2)", dialog._once_btn.text())
        dialog._once_btn.click()
        self.assertFalse(dialog._once_box.isHidden())

    def test_look_alikes_come_up_and_can_be_ticked_there(self):
        crowd = _party()
        crowd.between("mum", "side-on", 0.6)
        crowd.add("side-on")
        crowd.add("side-on")
        dialog, found = self._dialog(crowd)
        self.assertTrue(dialog._alike_box.isHidden())
        dialog._toggle(_person_in(found, "p0", "p1", "p2", "p3"))
        while not dialog._card.isHidden():          # one question at a time
            dialog._card._skip_btn.click()
        self.assertFalse(dialog._alike_box.isHidden())
        side_on = _person_in(found, "p10", "p11")
        self.assertEqual(2, len(dialog._tiles[side_on]))
        dialog._tiles[side_on][-1].click()
        self.app.processEvents()
        self.assertIn(side_on, dialog.chosen())
        self.assertTrue(dialog._tiles[side_on][0].isChecked())
        self.assertTrue(dialog._alike_box.isHidden())

    def test_forgetting_asks_first(self):
        dialog, _ = self._dialog()
        asked = []
        dialog.forget_requested.connect(lambda: asked.append(True))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            dialog._forget_btn.click()
        self.assertEqual([], asked)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog._forget_btn.click()
        self.assertEqual([True], asked)


class MainWindowFamilyTests(unittest.TestCase):
    """The whole way: choose once, only their photos are kept, the next folder knows them."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from app.ui.main_window import MainWindow
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        for target in ("app.ui.main_window.can_match_faces",):
            p = patch(target, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window._review_save_timer.stop)
        self.window._known_people = KnownPeople(os.path.join(temp.name, "people.db"))
        self.settings = {}
        self.window._settings.only_family = lambda: self.settings.get("only", False)
        self.window._settings.save_only_family = lambda value: self.settings.update(only=value)
        self.window._load_thumbnails = lambda *_: None
        self.window._prune_caches = lambda *_: None
        self.temp = temp.name

    def _open(self, crowd, name):
        folder = os.path.join(self.temp, name)
        os.makedirs(os.path.join(folder, ".photobrain"))
        if self.window.store:
            self.window.store.close()
        store = SessionStore(os.path.join(folder, ".photobrain", "session.db"))
        self.addCleanup(store.close)
        store.create_session("s", folder)
        store.insert_photos_batch("s", crowd.photos)
        store.insert_clusters_batch("s", [Cluster(id=p.cluster_id, label="x", member_count=1) for p in crowd.photos])
        store.save_face_prints("s", crowd.prints)
        self.window.store, self.window.session_id, self.window.source_folder = store, "s", folder
        self.window._folder_people = None
        self.window._load_final_check()
        return self.window.final_check_view

    def _kept(self, view):
        return {p.id for p in view.get_all_photos() if p.verdict == Verdict.KEEP}

    def _choose(self, *photo_ids):
        def answer(dialog):
            dialog._chosen = {_person_in(dialog._people, *photo_ids)}
            return QDialog.Accepted
        return patch.object(PeopleDialog, "exec", answer)

    def test_choose_once_and_the_next_folder_knows(self):
        crowd = _party()
        view = self._open(crowd, "wedding")
        self.assertFalse(view._people_box.isHidden())
        self.assertEqual(10, len(self._kept(view)))
        with self._choose("p0", "p1", "p2", "p3"):
            view._family_btn.click()                # nobody known yet: it asks
        self.assertEqual({"p0", "p1", "p2", "p3"}, self._kept(view))
        self.assertTrue(view._family_btn.isChecked())
        self.assertTrue(view._people_note.isHidden())
        view._show_tab("aside")
        self.assertIn("without your family", view._tab_hint.text())
        view._everyone_btn.click()
        self.assertEqual(10, len(self._kept(view)))
        view._family_btn.click()                    # known now: no question
        self.assertEqual({"p0", "p1", "p2", "p3"}, self._kept(view))

        crowd.photos, crowd.prints = [], {}
        for names in (("g7", "mum"), ("g7",), ("g8", "g9"), ("mum",)):
            crowd.add(*names)
        self.assertEqual({"p0", "p3"}, self._kept(self._open(crowd, "trip")))

        crowd.photos, crowd.prints = [], {}
        for names in (("g7",), ("g8", "g7"), ()):
            crowd.add(*names)
        view = self._open(crowd, "office")          # none of them here: nothing is thrown out
        self.assertEqual(3, len(self._kept(view)))
        self.assertTrue(view._everyone_btn.isChecked())
        self.assertIn("Nobody from your family", view._people_note.text())
        self.assertFalse(view._people_note.isHidden())

    def test_cancelling_changes_nothing(self):
        view = self._open(_party(), "wedding")
        with patch.object(PeopleDialog, "exec", return_value=QDialog.Rejected):
            view._family_btn.click()
        self.assertEqual(10, len(self._kept(view)))
        self.assertTrue(view._everyone_btn.isChecked())
        self.assertFalse(self.settings.get("only", False))

    def test_the_users_own_choice_survives_the_switch(self):
        view = self._open(_party(), "wedding")
        view._decide(["p9"], Verdict.KEEP)
        with self._choose("p0", "p1", "p2", "p3"):
            view._family_btn.click()
        self.assertEqual({"p0", "p1", "p2", "p3", "p9"}, self._kept(view))

    def test_forgetting_goes_back_to_everyone(self):
        view = self._open(_party(), "wedding")
        with self._choose("p0", "p1", "p2", "p3"):
            view._family_btn.click()
        with patch.object(QMessageBox, "information"):
            self.window._forget_faces()
        self.assertEqual(10, len(self._kept(view)))
        self.assertFalse(self.window._known_people.has_family())
        self.assertEqual({}, self.window.store.get_face_prints("s"))

    def test_a_scan_describes_faces_only_once_there_is_a_family(self):
        self.assertFalse(self.window._remember_folder_for_faces(self.temp))
        self.window._known_people.save([], [KnownPerson(0, True, np.eye(1, 128, dtype=np.float32))])
        self.assertTrue(self.window._remember_folder_for_faces(self.temp))
        self.window._face_detection_enabled = False
        self.assertFalse(self.window._remember_folder_for_faces(self.temp))

    def test_without_the_matching_file_nothing_is_offered(self):
        with patch("app.ui.main_window.can_match_faces", return_value=False):
            view = self._open(_party(), "wedding")
        self.assertTrue(view._people_box.isHidden())


class RealModelTests(unittest.TestCase):
    """The real model on drawn faces: prints line up with faces and don't depend on size."""

    @classmethod
    def tearDownClass(cls):
        faces.cleanup()

    def test_the_same_drawing_matches_at_any_size(self):
        picture = draw_people(1600, 900, [(350, 450, 500, False), (1150, 450, 260, False)])
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            cv2.imwrite(path, cv2.cvtColor(picture, cv2.COLOR_RGB2BGR))
            result = faces.analyze_photo(path, with_prints=True)
            later = faces.read_face_prints(path, result["faces"])
            without = faces.analyze_photo(path)
        prints = np.frombuffer(result["face_prints"], np.float32).reshape(-1, 128)
        self.assertEqual(2, len(prints))
        self.assertEqual(2, result["face_count"])
        self.assertGreater(float(prints[0] @ prints[1]), 0.8)
        # Read again later from the stored positions: the same people come out.
        self.assertGreater(float((np.frombuffer(later, np.float32).reshape(-1, 128) * prints).sum(1).min()), 0.9)
        self.assertEqual(b"", without["face_prints"])


if __name__ == "__main__":
    unittest.main()
