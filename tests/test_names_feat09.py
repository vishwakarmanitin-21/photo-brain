"""FEAT-09: PhotoBrain shows the faces it sees most and asks for a name or relation.
The people here are made of random numbers, never of real faces."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from tests import private_profile  # noqa: F401  (never the user's real family)
from app.core.known_people import KnownPeople
from app.ui.final_check_view import FinalCheckView
from app.ui.name_card import clean_name
from app.ui.people_dialog import PeopleDialog
from tests.test_family import Crowd, _party, _person_in

MUM, DAD = ("p0", "p1", "p2", "p3"), ("p1", "p2", "p4")


class NamesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.path = os.path.join(temp.name, "people.db")
        self.known = KnownPeople(self.path)

    def _next_day(self, crowd, *photos):
        crowd.photos, crowd.prints = [], {}
        for names in photos:
            crowd.add(*names)
        return crowd.look(self.known.everyone())

    def _family(self):
        return {p.name: len(p.examples) for p in self.known.everyone() if p.is_family}


class RememberingNamesTests(NamesTestCase):
    def test_a_name_comes_back_in_the_next_folder(self):
        crowd = _party()
        found = crowd.look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Mom"}))
        found = self._next_day(crowd, ("g7", "mum"), ("g7",), ("mum",))
        self.assertEqual(["Mom"], found.family_names())

    def test_two_looks_with_one_name_are_one_person(self):
        crowd = _party()
        for _ in range(5):
            crowd.add("side")                           # mum, but nothing like her from the front
        found = crowd.look()
        mum, side = _person_in(found, *MUM), _person_in(found, "p10", "p11", "p12", "p13", "p14")
        self.known.save(*found.learn({mum, side}, {mum: "mom", side: "Mom"}))
        self.assertEqual({"Mom": 9}, self._family())
        found = self._next_day(crowd, ("side",), ("side",), ("mum",), ("g8",))
        self.assertEqual({_person_in(found, "p0", "p1"), _person_in(found, "p2")}, found.family())

    def test_a_name_from_an_earlier_folder_gets_the_new_look(self):
        crowd = _party()
        found = crowd.look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Mom"}))
        found = self._next_day(crowd, ("side",), ("side",), ("g8",))
        side = _person_in(found, "p0", "p1")
        self.assertEqual(set(), found.family())
        self.known.save(*found.learn({side}, {side: "Mom"}))
        self.assertEqual({"Mom": 6}, self._family())

    def test_somebody_chosen_without_a_name_can_get_one_later(self):
        crowd = _party()
        found = crowd.look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}))
        found.use(self.known.everyone())
        self.known.save(*found.learn({mum}, {mum: "Mom"}))
        self.assertEqual({"Mom": 4}, self._family())

    def test_an_unnamed_double_of_somebody_named_joins_them(self):
        crowd = _party()
        crowd.add("side"), crowd.add("side")
        found = crowd.look()
        mum, side = _person_in(found, *MUM), _person_in(found, "p10", "p11")
        self.known.save(*found.learn({mum, side}, {mum: "Mom"}))
        self.assertEqual({"Mom": 4, "": 2}, self._family())
        found.use(self.known.everyone())
        self.known.save(*found.learn({mum, side}, {mum: "Mom", side: "Mom"}))
        self.assertEqual({"Mom": 6}, self._family())

    def test_a_new_name_or_somebody_else(self):
        crowd = _party()
        found = crowd.look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Aunt"}))
        found.use(self.known.everyone())
        self.known.save(*found.learn({mum}, {mum: "Mom"}, {"Aunt": "Mom"}))
        self.assertEqual({"Mom": 4}, self._family())
        found = self._next_day(crowd, ("mum",), ("mum",), ("g8",))      # taken for Mom, but it's her twin
        twin = _person_in(found, "p0", "p1")
        self.known.save(*found.learn({twin}, {twin: "Twin"}))
        self.assertEqual({"Mom": 4, "Twin": 2}, self._family())
        found.use(self.known.everyone())
        self.assertEqual(["Twin"], found.family_names())

    def test_not_family_is_remembered(self):
        crowd = _party()
        found = crowd.look()
        guest = found.people[0].number if found.people[0].photo_ids != MUM else found.people[1].number
        self.known.save(*found.learn(set(), strangers={guest}))
        found = crowd.look(self.known.everyone())
        self.assertEqual({guest}, {p.number for p in found.people if p.is_stranger})
        self.assertFalse(self.known.has_family())
        self.known.save(*found.learn(set(), strangers={guest}))         # said twice, kept once
        self.assertEqual(1, len(self.known.everyone()))
        self.known.save(*found.learn({guest}, {guest: "Uncle"}))        # and it can be taken back
        self.assertEqual([("Uncle", True)], [(p.name, p.is_family) for p in self.known.everyone()])

    def test_people_remembered_before_names_existed(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute("CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT, is_family INTEGER NOT NULL, prints BLOB NOT NULL)")
            conn.execute("INSERT INTO people (is_family, prints) VALUES (1, ?)", (np.eye(1, 128, dtype=np.float32).tobytes(),))
        conn.close()
        self.assertEqual({"": 1}, self._family())

    def test_forgetting_erases_the_names(self):
        found = _party().look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Zebedee"}))
        with open(self.path, "rb") as f:
            self.assertIn(b"Zebedee", f.read())
        self.known.forget_everything()
        with open(self.path, "rb") as f:
            self.assertNotIn(b"Zebedee", f.read())

    def test_who_it_may_be(self):
        crowd = _party()
        crowd.between("mum", "side", 0.6)
        crowd.add("side"), crowd.add("side")
        found = crowd.look()
        mum, dad, side = _person_in(found, *MUM), _person_in(found, *DAD), _person_in(found, "p10", "p11")
        self.assertEqual(["Mom"], found.likely_names(side, {mum: "Mom", dad: "Dad"}))
        crowd.add("mum", "side"), crowd.add("mum", "side")      # side by side: somebody else
        found = crowd.look()
        mum, side = (next(p.number for p in found.people if i in p.photo_ids) for i in ("p3", "p10"))
        self.assertEqual([], found.likely_names(side, {mum: "Mom"}))


class AskingTests(NamesTestCase):
    def _dialog(self, crowd=None):
        crowd = crowd or _party()
        self.found = crowd.look(self.known.everyone())
        dialog = PeopleDialog(self.found, crowd.photos)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        return dialog

    def _asked(self, dialog):
        return None if dialog._card.isHidden() else dialog._card.person.number

    def _chips(self, dialog):
        layout = dialog._card._chips
        return {layout.itemAt(i).widget().text(): layout.itemAt(i).widget() for i in range(layout.count())}

    def _finish(self, dialog):
        while self._asked(dialog) is not None:
            dialog._card._skip_btn.click()

    def test_it_asks_about_whoever_is_seen_most_and_goes_on(self):
        dialog = self._dialog()
        asked = []
        while self._asked(dialog) is not None:
            asked.append(self._asked(dialog))
            self.assertEqual("Who is this?", dialog._card.title.text())
            dialog._card._skip_btn.click()
        self.assertEqual([p.number for p in self.found.people if len(p.photo_ids) >= 3], asked)
        self.assertEqual(set(), dialog.chosen())

    def test_one_click_names_and_chooses(self):
        dialog = self._dialog()
        mum = _person_in(self.found, *MUM)
        dialog._ask_about(mum)
        QTest.mouseClick(self._chips(dialog)["Mom"], Qt.LeftButton)
        self.assertEqual(({mum}, {mum: "Mom"}), (dialog.chosen(), dialog.names()))
        self.assertEqual("Mom", dialog._tiles[mum][0]._name)
        self.assertNotEqual(mum, self._asked(dialog))
        self.assertNotIn("Mom", self._chips(dialog))            # there is one already

    def test_typing_a_name_and_enter_doesnt_close_the_screen(self):
        dialog = self._dialog()
        first = self._asked(dialog)
        dialog._chosen.add(_person_in(self.found, *DAD) if first != _person_in(self.found, *DAD) else first)
        dialog._refresh()
        asked = self._asked(dialog)
        dialog._card.field.setText("  Papa   ji ")
        QTest.keyClick(dialog._card.field, Qt.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.assertEqual("Papa ji", dialog.names()[asked])
        dialog._card.field.setText("   ")
        self.assertFalse(dialog._card._add_btn.isEnabled())
        self.assertLessEqual(len(clean_name("x" * 200)), 40)

    def test_clicking_somebody_asks_about_them(self):
        dialog = self._dialog()
        self._finish(dialog)
        mum = _person_in(self.found, *MUM)
        QTest.mouseClick(dialog._tiles[mum][0], Qt.LeftButton)
        self.assertEqual(mum, self._asked(dialog))
        dialog._card._skip_btn.click()                          # a name is not a must
        self.assertEqual(({mum}, {}), (dialog.chosen(), dialog.names()))
        self.assertTrue(dialog._ok.isEnabled())

    def test_a_look_alike_is_asked_about_too(self):
        crowd = _party()
        crowd.between("mum", "side", 0.6)
        crowd.add("side"), crowd.add("side")
        dialog = self._dialog(crowd)
        mum, side = _person_in(self.found, *MUM), _person_in(self.found, "p10", "p11")
        dialog._name(mum, "Mom")
        while self._asked(dialog) != side:
            dialog._card._skip_btn.click()
        self.assertEqual("Is this Mom?", dialog._card.title.text())
        self._chips(dialog)["Yes, Mom"].click()
        self.assertEqual({mum: "Mom", side: "Mom"}, dialog.names())

    def test_two_people_in_one_photo_cant_share_a_name(self):
        dialog = self._dialog()
        mum, dad = _person_in(self.found, *MUM), _person_in(self.found, *DAD)
        dialog._name(mum, "Mom")
        dialog._ask_about(dad)
        dialog._name(dad, "mom")
        self.assertEqual({mum: "Mom"}, dialog.names())
        self.assertIn("already somebody else", dialog._card._problem.text())
        self.assertFalse(dialog._card._problem.isHidden())

    def test_not_family(self):
        dialog = self._dialog()
        asked = self._asked(dialog)
        dialog._card._stranger_btn.click()
        self.assertEqual({asked}, dialog.strangers())
        self.assertNotEqual(asked, self._asked(dialog))
        dialog._toggle(asked)                                   # changed their mind
        self.assertEqual(set(), dialog.strangers())

    def test_renaming_asks_if_it_is_the_same_person(self):
        found = _party().look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Aunt"}))
        for press, renamed in (("Yes, call Aunt Mom", {"Aunt": "Mom"}), ("No, this isn't Aunt", {})):
            dialog = self._dialog()
            self.assertEqual("Aunt", dialog._name_of(mum))

            def answer(box):
                box.clickedButton = lambda: next(b for b in box.buttons() if b.text() == press)
            tile = dialog._tiles[mum][0]
            tile.findChild(QPushButton).click()
            self.assertEqual(mum, self._asked(dialog))
            with patch.object(QMessageBox, "exec", answer):
                dialog._name(mum, "Mom")
            self.assertEqual(({mum: "Mom"}, renamed), (dialog.names(), dialog.renamed()), press)

    def test_known_people_are_not_asked_about_again(self):
        found = _party().look()
        mum = _person_in(found, *MUM)
        self.known.save(*found.learn({mum}, {mum: "Mom"}, strangers={_person_in(found, *DAD)}))
        dialog = self._dialog()
        asked = set()
        while self._asked(dialog) is not None:
            asked.add(self._asked(dialog))
            dialog._card._skip_btn.click()
        self.assertTrue(asked.isdisjoint({mum, _person_in(found, *DAD)}))
        self.assertEqual({mum: "Mom"}, dialog.names())


class NamesOnTheFinalCheckTests(NamesTestCase):
    def test_it_says_whose_photos_are_kept(self):
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        view.set_family({}, ["Mom", "Dad", "Wife", "Son", "Daughter", "Me"])
        self.assertEqual("Mom, Dad, Wife, Son and 2 more", view._people_note.text())
        self.assertFalse(view._people_note.isHidden())
        view.set_family(None)
        self.assertTrue(view._people_note.isHidden())


if __name__ == "__main__":
    unittest.main()
