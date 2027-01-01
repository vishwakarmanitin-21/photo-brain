"""The app decides on every photo; the user only checks the result."""
import time
import unittest
from datetime import datetime, timedelta

from app.core.auto_shortlist import Amount, apply_suggestions, find_fault, suggest
from app.core.family import FamilyMatch
from app.core.models import Face, Photo, Verdict

START = datetime(2026, 11, 30, 10, 0, 0)
LOOK_A, LOOK_A2, LOOK_B = "ff00ff00ff00ff00", "ff00ff00ff00ffff", "00ff00ff00ff00ff"   # 8 apart; 64 apart


def _photo(pid, at=0.0, score=0.7, look=LOOK_A, **kw) -> Photo:
    fields = dict(sharpness=150.0, brightness=128.0, cluster_id=f"c-{pid}", event_id="e", sha256=pid)
    fields.update(kw)
    taken = (START + timedelta(seconds=at)).isoformat() if at is not None else None
    return Photo(id=pid, filepath=f"C:/x/{pid}.jpg", filename=f"{pid}.jpg", file_size=1,
                 phash=look, quality_score=score, exif_datetime=taken, **fields)


def _kept(photos, amount=Amount.BALANCED):
    return {pid for pid, s in suggest(photos, amount).items() if s.verdict == Verdict.KEEP}


class MomentTests(unittest.TestCase):
    def test_keeps_the_best_shot_of_a_moment(self):
        photos = [_photo("a", 0, 0.60), _photo("b", 20, 0.75, LOOK_A2), _photo("c", 40, 0.65)]
        result = suggest(photos)
        self.assertEqual({"b"}, _kept(photos))
        self.assertEqual("b", result["a"].better_photo_id)
        self.assertEqual("Better shot kept", result["a"].reason)

    def test_different_looking_shots_are_both_kept(self):
        self.assertEqual({"cake", "mum"}, _kept([_photo("cake", 0), _photo("mum", 5, look=LOOK_B)]))

    def test_loosely_alike_shots_are_one_moment_only_in_a_burst(self):
        loose = "ff00ff00ff0f00ff"      # 20 of 64 apart from LOOK_A
        self.assertEqual({"a"}, _kept([_photo("a", 0, 0.8), _photo("b", 5, look=loose)]))
        self.assertEqual({"a", "b"}, _kept([_photo("a", 0, 0.8), _photo("b", 25, look=loose)]))

    def test_same_look_much_later_is_a_new_moment(self):
        self.assertEqual({"a", "b"}, _kept([_photo("a", 0), _photo("b", 600)]))

    def test_steady_shooting_does_not_chain_into_one_moment(self):
        # One look-alike every 30 s for 20 minutes is many moments, not one.
        photos = [_photo(f"p{i:02}", i * 30, 0.7 - i * 0.001) for i in range(40)]
        self.assertGreaterEqual(len(_kept(photos)), 10)

    def test_undated_photos_only_group_by_near_identical(self):
        photos = [_photo("a", None, 0.7, cluster_id="g"), _photo("b", None, 0.6, cluster_id="g"),
                  _photo("c", None, 0.6)]
        self.assertEqual({"a", "c"}, _kept(photos))

    def test_undated_whatsapp_pictures_group_by_their_order(self):
        def sent(number, day="20211010", look=LOOK_A, score=0.6, at=None):
            photo = _photo(f"IMG-{day}-WA{number:04}", at, score, look)
            return photo

        first = sent(47, score=0.8)
        self.assertEqual({first.id}, _kept([first, sent(49, look=LOOK_A2)]))
        self.assertEqual(first.id, suggest([first, sent(49)])["IMG-20211010-WA0049"].better_photo_id)
        for other in (sent(58), sent(49, day="20211011"), sent(49, look="ff00ff00ff0f00ff"), sent(49, look=""),
                      sent(49, at=0)):      # too far, another day, too different, unreadable, has its own time
            self.assertEqual({first.id, other.id}, _kept([first, other]), other)

    def test_exact_copy_says_so(self):
        photos = [_photo("a", 0, sha256="same", cluster_id="g"), _photo("b", 0, sha256="same", cluster_id="g")]
        self.assertEqual("Exact copy", suggest(photos)["b"].reason)


def _faces(main, passers_by=0):
    return tuple(Face(0.1, 0.1, 0.1, 0.1, main=k < main, sharpness=90.0, eyes_open=0.9, frontal=0.9)
                 for k in range(main + passers_by))


class EverybodySeenTests(unittest.TestCase):
    """In a series, the shot with everybody in it wins over a slightly better one without."""

    def _pair(self, many, few, look=LOOK_A2, at=5):
        return [_photo("many", 0, 0.65, faces=_faces(many)), _photo("few", at, 0.72, look, faces=_faces(few))]

    def test_shot_showing_everybody_is_kept(self):
        photos = self._pair(3, 2)
        self.assertEqual({"many"}, _kept(photos))
        result = suggest(photos)["few"]
        self.assertEqual(("Better shot kept", "many", False), (result.reason, result.better_photo_id, result.check))

    def test_it_also_holds_within_a_group_without_times(self):
        photos = [_photo(p.id, None, p.quality_score, faces=p.faces, cluster_id="g") for p in self._pair(2, 1)]
        self.assertEqual({"many"}, _kept(photos))

    def test_other_moments_do_not_count(self):
        for photos in (self._pair(3, 1, look=LOOK_B), self._pair(3, 1, at=600)):
            self.assertEqual({"many", "few"}, _kept(photos))

    def test_passers_by_do_not_count(self):
        photos = [_photo("street", 0, 0.65, faces=_faces(1, passers_by=5)), _photo("clean", 5, 0.72, faces=_faces(1))]
        self.assertEqual({"clean"}, _kept(photos))

    def test_one_face_more_in_a_crowd_decides_nothing(self):
        self.assertEqual({"few"}, _kept(self._pair(9, 8)))
        self.assertEqual({"many"}, _kept(self._pair(12, 7)))

    def test_a_spoiled_shot_does_not_win_by_showing_more_people(self):
        spoiled = _photo("many", 0, 0.65, faces=_faces(3), face_count=3, face_sharpness=5.0)
        self.assertEqual({"few"}, _kept([spoiled, self._pair(3, 2)[1]]))

    def test_the_weakest_of_an_event_are_still_the_ones_with_the_lowest_score(self):
        # Showing few of the people of its moment says nothing about a shot kept on its own.
        photos = [_photo(f"p{i}", i * 600, 0.5 + i * 0.05, faces=_faces(1)) for i in range(4)]
        self.assertEqual({"p2", "p3"}, _kept(photos, Amount.BEST))

    def test_with_my_family_only_family_counts(self):
        group, pair = _photo("many", 0, 0.7, faces=_faces(6)), _photo("few", 5, 0.7, faces=_faces(2))
        one, both = FamilyMatch(True, group.faces[:1]), FamilyMatch(True, pair.faces[:2])
        kept = {i for i, s in suggest([group, pair], family={"many": one, "few": both}).items() if s.verdict == Verdict.KEEP}
        self.assertEqual({"few"}, kept)


class TakingTurnsTests(unittest.TestCase):
    """Only the best, on an outing: everybody poses in front of the same view, one after the other."""

    def _keeps(self, first, second, look=LOOK_B, amount=Amount.BEST):
        photos = [_photo("a", 0, 0.8), _photo("b", 40, 0.7, look), _photo("weak", 4000, 0.5),
                  _photo("weaker", 8000, 0.45)]
        family = {"a": FamilyMatch(True, people=frozenset(first)), "b": FamilyMatch(True, people=frozenset(second)),
                  "weak": FamilyMatch(True), "weaker": FamilyMatch(True)}
        return {i for i, s in suggest(photos, amount, family).items() if s.verdict == Verdict.KEEP}

    def test_other_people_are_another_moment(self):
        self.assertEqual({"a", "b"}, self._keeps({"Papa", "Mom"}, {"Son"}))
        self.assertEqual({"a", "b"}, self._keeps({"Papa", "Mom", "Son"}, {"Son"}))

    def test_the_same_people_are_one_moment(self):
        self.assertNotIn("b", self._keeps({"Son"}, {"Son"}))

    def test_other_people_in_the_same_picture_are_one_moment(self):
        # Somebody was not recognised in one of two shots of the same scene.
        self.assertNotIn("b", self._keeps({"Papa", "Mom"}, {"Papa"}, LOOK_A2))

    def test_not_knowing_who_is_in_it_changes_nothing(self):
        self.assertNotIn("b", self._keeps({"Son"}, set()))


class FacesDecideTests(unittest.TestCase):
    """Within one moment the shot in which the people look best is kept, for everyone too."""
    CLEAR = dict(main=True, sharpness=120.0, eyes_open=0.9, frontal=0.8)

    def _face(self, **changes):
        return Face(0.1, 0.1, 0.1, 0.15, **{**self.CLEAR, "smile": 0.7, **changes})

    def _keeps(self, better, worse):
        """`better` shows these faces and the whole photo scores a little lower."""
        self.assertEqual({"better"}, _kept([
            _photo("better", 0, 0.70, faces=better), _photo("worse", 5, 0.73, LOOK_A2, faces=worse)]))

    def test_the_better_faces_win_over_the_sharper_background(self):
        self._keeps((self._face(),), (self._face(smile=0.0, frontal=0.3),))

    def test_a_blur_a_covered_face_or_a_back_is_nobody_shown(self):
        extras = {"blurred": dict(sharpness=5.0), "covered": dict(eyes_open=None, smile=None, frontal=None),
                  "turned away": dict(frontal=0.0)}
        for what, changes in extras.items():
            with self.subTest(what):
                self._keeps((self._face(),), (self._face(), self._face(**changes)))

    def test_those_behind_somebody_in_front_are_still_shown(self):
        behind = Face(0.5, 0.5, 0.04, 0.06, sharpness=60.0, eyes_open=0.9, smile=0.5, frontal=0.8)
        three = tuple(self._face(smile=0.1, frontal=0.5) for _ in range(3))
        self._keeps((self._face(), behind, behind), three)

    def test_different_moments_are_still_ranked_by_the_whole_photo(self):
        photos = [_photo("plain", 0, 0.80), _photo("face", 600, 0.55, faces=(self._face(),))]
        self.assertEqual({"plain"}, _kept(photos, Amount.BEST))


class FaultTests(unittest.TestCase):
    def test_faults_in_plain_words(self):
        face = dict(face_count=1, face_sharpness=90.0, eyes_open_score=0.8)
        self.assertIsNone(find_fault(_photo("ok", **face)))
        self.assertEqual("Faces blurred", find_fault(_photo("soft", **{**face, "face_sharpness": 8.0})))
        self.assertEqual("Eyes closed", find_fault(_photo("blink", **{**face, "eyes_open_score": 0.1})))
        self.assertIsNone(find_fault(_photo("crowd", **{**face, "face_count": 12, "eyes_open_score": 0.1})))
        self.assertEqual("Blurry", find_fault(_photo("blur", score=0.1)))
        self.assertEqual("Too dark", find_fault(_photo("dark", score=0.1, brightness=15.0)))
        self.assertEqual("Too bright", find_fault(_photo("white", score=0.1, brightness=250.0)))

    def test_face_not_measured_is_not_a_fault(self):
        self.assertIsNone(find_fault(_photo("old", face_count=1, face_sharpness=0.0, eyes_open_score=0.0)))

    def test_faultless_shot_wins_even_with_a_lower_score(self):
        blink = _photo("blink", 0, 0.80, face_count=1, eyes_open_score=0.1, face_sharpness=90.0)
        fine = _photo("fine", 10, 0.60, face_count=1, eyes_open_score=0.9, face_sharpness=90.0)
        self.assertEqual({"fine"}, _kept([blink, fine]))

    def test_only_shot_of_a_moment_is_shown_to_the_user(self):
        blink = [_photo("blink", face_count=1, eyes_open_score=0.1, face_sharpness=90.0)]
        balanced, more = suggest(blink)["blink"], suggest(blink, Amount.MORE)["blink"]
        self.assertEqual((Verdict.ARCHIVE, True), (balanced.verdict, balanced.check))
        self.assertEqual((Verdict.KEEP, True), (more.verdict, more.check))

    def test_a_moment_with_only_soft_faces_is_kept_for_the_user_to_check(self):
        def soft(sharpness, amount=Amount.BALANCED):
            photo = _photo("soft", face_count=1, eyes_open_score=0.9, face_sharpness=sharpness)
            found = suggest([photo], amount)["soft"]
            return found.verdict, found.check

        self.assertEqual((Verdict.KEEP, True), soft(10.0))
        self.assertEqual((Verdict.ARCHIVE, True), soft(5.0), "plainly blurred")
        self.assertEqual((Verdict.ARCHIVE, True), soft(10.0, Amount.BEST))

    def test_a_soft_shot_never_replaces_a_sharp_one(self):
        soft = _photo("soft", 0, 0.8, face_count=1, eyes_open_score=0.9, face_sharpness=10.0)
        self.assertEqual({"sharp"}, _kept([soft, _photo("sharp", 5, 0.6, face_count=1, eyes_open_score=0.9, face_sharpness=90.0)]))

    def test_unreadable_file_is_never_moved(self):
        result = suggest([_photo("dead", score=0.0, sharpness=0.0, brightness=0.0)])["dead"]
        self.assertEqual((Verdict.REVIEW, True), (result.verdict, result.check))


class AmountTests(unittest.TestCase):
    def setUp(self):
        self.photos = [
            _photo(f"p{i:03}", i * 25, 0.5 + (i * 37 % 40) / 100, (LOOK_A, LOOK_A2, LOOK_B)[i % 3])
            for i in range(120)
        ]

    def test_each_level_keeps_fewer(self):
        more, balanced, best = (len(_kept(self.photos, a)) for a in (Amount.MORE, Amount.BALANCED, Amount.BEST))
        self.assertGreater(more, balanced)
        self.assertGreater(balanced, best)
        self.assertGreater(best, 0)

    def test_every_photo_gets_a_reason_and_none_is_deleted(self):
        for amount in Amount:
            result = suggest(self.photos, amount)
            self.assertEqual({p.id for p in self.photos}, set(result))
            self.assertTrue(all(s.reason for s in result.values()))
            self.assertNotIn(Verdict.DELETE, {s.verdict for s in result.values()})

    def test_every_event_keeps_something_at_the_strictest_level(self):
        photos = [_photo("solo", 0, 0.4, event_id="trip")] + [_photo(f"w{i}", 9000 + i * 500, 0.9) for i in range(9)]
        self.assertIn("solo", _kept(photos, Amount.BEST))

    def test_result_does_not_depend_on_input_order(self):
        for amount in Amount:
            self.assertEqual(suggest(self.photos, amount), suggest(self.photos[::-1], amount))


class UserDecisionTests(unittest.TestCase):
    def test_user_decisions_stand_and_change_nothing_else(self):
        # Keeping a second shot of a moment must not drop the first one.
        extra = _photo("extra", 0, 0.4, user_override=True, verdict=Verdict.KEEP)
        dropped = _photo("dropped", 900, 0.9, user_override=True, verdict=Verdict.ARCHIVE)
        photos = [extra, dropped, _photo("best", 10, 0.9)]
        apply_suggestions(photos, suggest(photos))
        self.assertEqual([Verdict.KEEP, Verdict.ARCHIVE, Verdict.KEEP], [p.verdict for p in photos])

    def test_near_tie_between_different_views_is_flagged(self):
        result = suggest([_photo("a", 0, 0.700), _photo("b", 20, 0.695, LOOK_A2), _photo("c", 30, 0.5)])
        self.assertTrue(result["b"].check)
        self.assertFalse(result["c"].check)


class SpeedTests(unittest.TestCase):
    def test_ten_thousand_photos_in_about_a_second(self):
        looks = (LOOK_A, LOOK_A2, LOOK_B)
        photos = [_photo(f"p{i}", i * 4, (i * 7919 % 1000) / 1000 + 0.4, looks[i % 3]) for i in range(10_000)]
        start = time.perf_counter()
        suggest(photos)
        self.assertLess(time.perf_counter() - start, 3.0)


if __name__ == "__main__":
    unittest.main()
