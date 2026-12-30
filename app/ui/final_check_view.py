"""The final check: PhotoBrain has decided on every photo, the user looks it over.

This is the first screen after a scan. It opens on the photos the app is least sure
about, lets the user change any of them, and sorts the photos only when asked.
Widgets only: deciding is app.core.auto_shortlist, moving files is the main window.
"""
from collections import Counter
from typing import Iterable, Mapping, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from app.core.auto_shortlist import (
    Amount, Numbered, Suggestion, apply_suggestions, explain, suggest, suggest_number,
)
from app.core.family import FamilyMatch
from app.core.models import Cluster, Face, Photo, Verdict
from app.ui import theme
from app.ui.compare_dialog import CompareDialog
from app.ui.dialogs import _format_bytes
from app.ui.photo_grid import PhotoGrid
from app.ui.photo_viewer import PhotoViewer
from app.ui.wrap_layout import WrapLayout

_AMOUNT_TEXT = {
    Amount.MORE: ("Keep more", "Sets aside only near-identical shots taken seconds apart"),
    Amount.BALANCED: ("Balanced", "Keeps the best shot of each moment and sets aside faulty ones"),
    Amount.BEST: ("Only the best", "Keeps only the strongest shots, at least one from every event"),
}

CHECK, KEEPING, ASIDE, CLUTTER = "check", "keeping", "aside", "clutter"
_TAB_TEXT = {
    CHECK: ("Worth a look", "The closest decisions, each beside the shot that was kept. Click a photo’s coloured button to change it."),
    KEEPING: ("Keeping", "The photos PhotoBrain would keep. Click Keep on a photo to set it aside instead."),
    ASIDE: ("Setting aside", "Repeats, copies and weaker shots. They move to a separate folder; nothing is deleted."),
    CLUTTER: ("Not photos", "Screenshots, documents and forwarded graphics, the least certain first. They move to a folder "
                            "of their own, 06_NOT_PHOTOS. To keep them all, press Ctrl+A and then K."),
}
_ASIDE_FAMILY_HINT = ("Photos without your family, repeats and weaker shots. "
                      "They move to a separate folder; nothing is deleted.")
_TAB_EMPTY = {
    CHECK: "Nothing needs a look. Press “Sort my photos” when you are ready.",
    KEEPING: "No photos are being kept yet.",
    ASIDE: "No photos are being set aside.",
    CLUTTER: "You are keeping all of them.",
}


def _count(n: int, noun: str = "photo") -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


class FinalCheckView(theme.ThemedWidget):
    apply_requested = Signal()
    undo_requested = Signal()           # put the sorted photos back
    details_requested = Signal()        # the detailed review
    home_requested = Signal()
    open_kept_requested = Signal()
    copy_requested = Signal()           # copy photos to another folder
    free_space_requested = Signal()     # set-aside photos to the Recycle Bin
    review_state_changed = Signal()     # something to save
    amount_changed = Signal(str)
    count_changed = Signal(int)         # how many photos to keep; 0: no number
    family_requested = Signal()         # let the user point out their family
    only_family_requested = Signal(bool)    # keep only their photos, or everyone's

    def __init__(self, parent=None):
        super().__init__(parent)
        self._photos: list[Photo] = []          # every photo of the folder
        self._pending: list[Photo] = []         # those not sorted yet, by time taken
        self._pending_ids: set[str] = set()
        self._clusters: list[Cluster] = []
        self._by_id: dict[str, Photo] = {}
        self._by_amount: dict[Amount, dict[str, Suggestion]] = {}
        self._amount = Amount.BALANCED
        self._numbered: Optional[Numbered] = None       # instead of an amount: a number of photos
        self._moments: dict[str, list[str]] = {}    # by the shot suggested for it, the others of a moment
        self._family: Optional[Mapping[str, FamilyMatch]] = None    # None: everyone's photos
        self._people: Mapping[str, Mapping[Face, str]] = {}     # by photo, whose faces are in it
        self._same_person: Mapping[str, Mapping[Face, int]] = {}    # by photo, one number per person
        self._person = ""                       # show only this person's photos; "": all
        self._tab = CHECK
        self._undo: list[dict[str, tuple[Verdict, bool]]] = []
        self._build_ui()
        self.apply_styles()

    # ── building ──
    def _build_ui(self):
        self._pages = QStackedWidget()
        self._pages.addWidget(self._build_check_page())
        self._pages.addWidget(self._build_done_page())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._pages)

    def _build_check_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 18, 24, 16)
        layout.setSpacing(12)

        top = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(2)
        self._headline = self.label(theme.TITLE_PT, bold=True)
        self._subline = self.label(soft=True)
        words.addWidget(self._headline)
        words.addWidget(self._subline)
        top.addLayout(words, 1)
        self._home_btn = self.button("Home", theme.style_link, "Back to choosing a folder. Your choices are saved.")
        self._home_btn.clicked.connect(self.home_requested.emit)
        self._details_btn = self.button("Detailed review", theme.style_link,
                                         "Groups, filters and scores for every photo")
        self._details_btn.clicked.connect(self.details_requested.emit)
        self._undo_sort_btn = self.button("Put photos back", theme.style_link,
                                           "Move the photos sorted earlier back to where they were")
        self._undo_sort_btn.clicked.connect(self.undo_requested.emit)
        for button in (self._undo_sort_btn, self._details_btn, self._home_btn):
            top.addWidget(button, 0, Qt.AlignTop)
        layout.addLayout(top)

        choices = WrapLayout(8)
        people = QWidget()
        whose = QHBoxLayout(people)
        whose.setContentsMargins(0, 0, 16, 0)
        whose.setSpacing(8)
        whose.addWidget(self.label(text="Whose photos:"))
        self._everyone_btn = self.button("Everyone", theme.style_choice, "Keep good photos of anyone and anything")
        self._everyone_btn.clicked.connect(lambda: self._choose_people(False))
        self._family_btn = self.button("My family", theme.style_choice,
                                       "Keep only photos your family is in, judged by how they look")
        self._family_btn.clicked.connect(lambda: self._choose_people(True))
        self._people_group = QButtonGroup(self)
        self._change_family_btn = self.button("Name people…", theme.style_link,
                                              "See the faces PhotoBrain found, and say who they are")
        self._change_family_btn.clicked.connect(self.family_requested.emit)
        for button in (self._everyone_btn, self._family_btn):
            self._people_group.addButton(button)
            whose.addWidget(button)
        whose.addWidget(self._change_family_btn)
        self._people_note = self.label(theme.SMALL_PT, soft=True)
        whose.addWidget(self._people_note)
        self._people_box = people
        people.setVisible(False)
        choices.addWidget(people)

        how_many = QWidget()
        amounts = QHBoxLayout(how_many)
        amounts.setContentsMargins(0, 0, 16, 0)
        amounts.setSpacing(8)
        amounts.addWidget(self.label(text="How many to keep:"))
        self._amount_group = QButtonGroup(self)
        self._amount_buttons: dict[Amount, QPushButton] = {}
        for amount, (_text, tip) in _AMOUNT_TEXT.items():
            button = self.button("", theme.style_choice, tip)
            button.clicked.connect(lambda _=False, a=amount: self._choose_amount(a))
            self._amount_group.addButton(button)
            self._amount_buttons[amount] = button
            amounts.addWidget(button)
        self._number_btn = self.button("A number…", theme.style_choice,
                                       "Say how many photos you want, for example for an album. Every event keeps some.")
        self._number_btn.clicked.connect(self._choose_number)
        self._amount_group.addButton(self._number_btn)
        amounts.addWidget(self._number_btn)
        self._number = QSpinBox()
        self._number.setRange(1, 1)
        self._number.setKeyboardTracking(False)
        self._number.setAccessibleName("How many photos to keep")
        self._number.setMinimumSize(84, self._number_btn.sizeHint().height())
        self._number.setVisible(False)
        self._number.valueChanged.connect(lambda _: self._number_wait.start())
        amounts.addWidget(self._number)
        self._number_wait = QTimer(self)        # holding an arrow down asks once, at the end
        self._number_wait.setSingleShot(True)
        self._number_wait.setInterval(250)
        self._number_wait.timeout.connect(self._keep_number)
        choices.addWidget(how_many)
        self._names_box = QWidget()
        self._names_row = QHBoxLayout(self._names_box)
        self._names_row.setContentsMargins(0, 0, 0, 0)
        self._names_row.setSpacing(8)
        self._names_row.addWidget(self.label(text="Look at:"))
        self._name_buttons: dict[str, QPushButton] = {}
        self._names_box.setVisible(False)
        choices.addWidget(self._names_box)
        layout.addLayout(choices)

        tabs = QHBoxLayout()
        tabs.setSpacing(0)
        self._tab_group = QButtonGroup(self)
        self._tab_buttons: dict[str, QPushButton] = {}
        for tab in _TAB_TEXT:
            button = self.button("", theme.style_tab)
            button.clicked.connect(lambda _=False, t=tab: self._show_tab(t))
            self._tab_group.addButton(button)
            self._tab_buttons[tab] = button
            tabs.addWidget(button)
        self._tab_hint = self.label(theme.SMALL_PT, soft=True)
        self._tab_hint.setWordWrap(True)
        tabs.addSpacing(6)
        tabs.addWidget(self._tab_hint, 1)
        layout.addLayout(tabs)

        self._grid = PhotoGrid(self._reason)
        self._grid.toggle_requested.connect(self._toggle)
        self._grid.verdict_requested.connect(self._decide)
        self._grid.open_requested.connect(self._open_viewer)
        self._grid.compare_requested.connect(self._compare)
        self._grid.swap_requested.connect(self._swap)
        self._grid.selection_changed.connect(self._refresh_actions)
        self._empty = self.label(theme.HEADING_PT, soft=True)
        self._empty.setAlignment(Qt.AlignCenter)
        self._body = QStackedWidget()
        self._body.addWidget(self._grid)
        self._body.addWidget(self._empty)
        layout.addWidget(self._body, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._open_btn = self.button("View large", theme.style_secondary, "Enter or double-click")
        self._open_btn.clicked.connect(lambda: self._open_viewer(self._first_selected()))
        self._compare_btn = self.button("Compare with the kept shot", theme.style_secondary,
                                         "See both shots side by side (C)")
        self._compare_btn.clicked.connect(lambda: self._compare(self._first_selected()))
        self._swap_btn = self.button("Keep this one instead", theme.style_secondary,
                                      "Keeps this shot and sets the kept one of its moment aside (S)")
        self._swap_btn.clicked.connect(lambda: self._swap(self._first_selected()))
        self._undo_btn = self.button("Undo", theme.style_secondary, "Undo your last change (Ctrl+Z)")
        self._undo_btn.clicked.connect(self.undo_last_change)
        self._selection_label = self.label(theme.SMALL_PT, soft=True)
        self._selection_label.setWordWrap(True)
        self._selection_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)    # gives way in a narrow window
        for widget in (self._open_btn, self._compare_btn, self._swap_btn, self._undo_btn):
            bottom.addWidget(widget)
        bottom.addSpacing(6)
        bottom.addWidget(self._selection_label, 1)
        self._copy_btn = self.button("Copy to a folder…", theme.style_secondary,
                                      "Copies the photos you keep, or your family's, to another folder. These stay where they are.")
        self._copy_btn.clicked.connect(self.copy_requested.emit)
        bottom.addWidget(self._copy_btn)
        self._sort_btn = self.button("Sort my photos", theme.style_primary,
                                      "Moves the photos into folders. You can put them back afterwards.")
        self._sort_btn.clicked.connect(self.apply_requested.emit)
        bottom.addWidget(self._sort_btn)
        layout.addLayout(bottom)

        undo = QShortcut(QKeySequence.Undo, page)
        undo.setContext(Qt.WidgetWithChildrenShortcut)
        undo.activated.connect(self.undo_last_change)
        return page

    def _build_done_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)
        layout.addStretch(2)
        self._done_title = self.label(theme.TITLE_PT, bold=True, text="Your photos are sorted")
        self._done_text = self.label(theme.HEADING_PT, soft=True)
        for label in (self._done_title, self._done_text):
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addSpacing(14)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self._open_kept_btn = self.button("Open the kept photos", theme.style_primary)
        self._open_kept_btn.clicked.connect(self.open_kept_requested.emit)
        copy = self.button("Copy to a folder…", theme.style_secondary, "Copy the photos you keep to another folder, too")
        copy.clicked.connect(self.copy_requested.emit)
        self._free_btn = self.button("Free up space…", theme.style_secondary,
                                      "Move the set-aside photos to the Recycle Bin. You are asked first.")
        self._free_btn.clicked.connect(self.free_space_requested.emit)
        back = self.button("Put photos back", theme.style_secondary, "Move every photo back to where it was")
        back.clicked.connect(self.undo_requested.emit)
        home = self.button("Sort another folder", theme.style_secondary)
        home.clicked.connect(self.home_requested.emit)
        for button in (self._open_kept_btn, copy, self._free_btn, back, home):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(3)
        return page

    # ── data ──
    def load(self, photos: Iterable[Photo], clusters: list[Cluster], amount: Amount, can_undo: bool,
             family: Optional[Mapping[str, FamilyMatch]] = None,
             people: Optional[Mapping[str, Mapping[Face, str]]] = None, count: int = 0) -> None:
        """Show the app's decision for every photo not sorted yet. With `family`, only
        the photos in it are kept. `people`: by photo, whose faces are known. `count`:
        how many photos to keep, instead of the amount."""
        same_folder = bool(self._by_id)
        self._photos = list(photos)
        self._by_id = {p.id: p for p in self._photos}
        self._clusters = clusters
        sorted_already = {c.id for c in clusters if c.applied}
        self._pending = sorted((p for p in self._photos if p.cluster_id not in sorted_already),
                               key=lambda p: (p.exif_datetime or "9999", p.filepath))
        self._pending_ids = {p.id for p in self._pending}
        self._family = family
        self._show_people(people)
        self._by_amount = {a: suggest(self._photos, a, family) for a in Amount}
        self._amount = amount
        self._number.blockSignals(True)
        self._number.setRange(1, max(1, sum(not p.is_video for p in self._photos)))
        self._number.setValue(count or self._usual_number())
        self._number.blockSignals(False)
        self._numbered = suggest_number(self._photos, self._number.value(), family) if count else None
        self._find_moments()
        self._undo.clear()
        self._undo_sort_btn.setVisible(can_undo)
        self._show_whose()
        if not same_folder:
            self._tab = CHECK
        self._grid.forget_pictures()
        apply_suggestions(self._pending, self.suggestions())

        moving = any(p.verdict != Verdict.REVIEW for p in self._pending)
        if can_undo and not moving:
            self._show_done()
            theme.announce(self, f"{self._done_title.text()}. {self._done_text.text()}")
            return
        self._pages.setCurrentIndex(0)
        self._show_tab(self._tab if self._tab != CHECK else self._first_tab())
        self._grid.setFocus()
        theme.announce(self, f"{self._headline.text()}. {self._subline.text()}")

    def offer_family(self, possible: bool, nobody_recognised: bool = False) -> None:
        """Whether this folder can be searched for the user's family, and whether that
        was tried without finding anyone (then everybody's photos are kept)."""
        self._people_box.setVisible(possible)
        self._people_note.setText("Nobody from your family was recognised here." if nobody_recognised else "")
        self._people_note.setVisible(nobody_recognised)

    def tell_apart(self, numbers: Mapping[str, Mapping[Face, int]]) -> None:
        """By photo, a number for each face that is the same in all photos of one person."""
        self._same_person = numbers

    def set_family(self, family: Optional[Mapping[str, FamilyMatch]],
                   people: Optional[Mapping[str, Mapping[Face, str]]] = None) -> None:
        """Keep only these photos (None: everyone's). What the user decided stays."""
        self._family = family
        self._people_note.setVisible(False)
        self._show_people(people)
        self._by_amount = {a: suggest(self._photos, a, family) for a in Amount}
        if self._numbered is not None:
            self._numbered = suggest_number(self._photos, self._number.value(), family)
        self._find_moments()
        apply_suggestions(self._pending, self.suggestions())
        self._show_whose()
        self._show_tab(self._first_tab())
        self.review_state_changed.emit()

    def _show_people(self, people: Optional[Mapping[str, Mapping[Face, str]]]) -> None:
        """A button for everybody known by name here, most seen first."""
        self._people = people or {}
        seen = Counter(name for photo in self._pending for name in set(self._people.get(photo.id, {}).values()))
        for button in self._name_buttons.values():
            self._stylers.pop(button, None)
            self._names_row.removeWidget(button)
            button.deleteLater()
        self._name_buttons = {}
        for name, count in sorted(seen.items(), key=lambda s: (-s[1], s[0])):
            # An "&" in a name would underline the next letter.
            button = self.button(f"{name.replace('&', '&&')}  {count:,}", theme.style_choice,
                                 f"Show only the photos with {name}. This changes no decision.")
            theme.style_choice(button)
            button.clicked.connect(lambda _=False, n=name: self._look_at(n))
            self._names_row.addWidget(button)
            self._name_buttons[name] = button
        self._names_box.setVisible(bool(seen))
        if self._person not in seen:
            self._person = ""
        self._mark_person()

    def _look_at(self, name: str) -> None:
        """Show only this person's photos, or everything again."""
        self._person = "" if name == self._person else name
        self._mark_person()
        shown = self._tab if not self._person or self._in_view(self._tab) else next(
            (tab for tab in (KEEPING, ASIDE, CLUTTER) if self._in_view(tab)), self._tab)
        self._show_tab(shown)

    def _mark_person(self) -> None:
        for name, button in self._name_buttons.items():
            button.setChecked(name == self._person)

    def only_family(self) -> bool:
        return self._family is not None

    def _choose_people(self, only_family: bool) -> None:
        self._show_whose()      # the choice shows once it is made, not when it is asked for
        if only_family != self.only_family():
            self.only_family_requested.emit(only_family)

    def _show_whose(self) -> None:
        (self._family_btn if self.only_family() else self._everyone_btn).setChecked(True)

    def reset(self) -> None:
        """Forget the folder, so the next one starts at the first tab."""
        self._photos, self._pending, self._clusters, self._by_id = [], [], [], {}
        self._person = ""
        self._grid.set_photos([])
        self._grid.forget_pictures()

    def _show_done(self):
        done = [p for p in self._photos if p.verdict != Verdict.REVIEW]
        kept = sum(p.verdict == Verdict.KEEP for p in done)
        aside = sum(p.verdict == Verdict.ARCHIVE for p in done)
        left = sum(p.verdict == Verdict.REVIEW for p in self._photos)
        noun = "file" if self._has_videos() else "photo"
        can_go = sum(p.file_size or 0 for p in done if p.verdict == Verdict.ARCHIVE and not p.clutter)
        text = f"{_count(kept, noun)} kept."
        if aside:
            text += f" {_count(aside, noun)} set aside in their own folder."
        if can_go:
            text += f"\nThe set-aside {noun}s take up {_format_bytes(can_go)}. Free that space when you are sure you don't need them."
        self._free_btn.setVisible(can_go > 0)
        if left:
            text += f"\n{_count(left, noun)} could not be decided and stayed where they were."
        self._done_text.setText(text)
        self._open_kept_btn.setVisible(kept > 0)
        self._pages.setCurrentIndex(1)

    def get_all_photos(self) -> list[Photo]:
        return self._photos

    def get_all_clusters(self) -> list[Cluster]:
        return self._clusters

    def shown_photos(self) -> list[Photo]:
        return self._grid.photos()

    def amount(self) -> Amount:
        return self._amount

    def on_thumb_ready(self, photo_id: str, _path: str) -> None:
        self._grid.picture_changed(photo_id)

    # ── what is shown ──
    def suggestions(self) -> dict[str, Suggestion]:
        return self._numbered.suggestions if self._numbered is not None else self._by_amount.get(self._amount, {})

    def _reason(self, photo: Photo) -> str:
        return explain(photo, self.suggestions().get(photo.id))

    def _first_tab(self) -> str:
        """Where the user's look is needed most."""
        return next((tab for tab in (CHECK, CLUTTER) if self._in_tab(tab)), KEEPING)

    def _is_clutter(self, photo: Photo) -> bool:
        return self.suggestions()[photo.id].clutter

    def _in_tab(self, tab: str) -> list[Photo]:
        if tab == KEEPING:
            return [p for p in self._pending if p.verdict == Verdict.KEEP]
        if tab in (ASIDE, CLUTTER):
            found = [p for p in self._pending if p.verdict in (Verdict.ARCHIVE, Verdict.DELETE)
                     and self._is_clutter(p) == (tab == CLUTTER)]
            return sorted(found, key=lambda p: (p.clutter, p.filepath)) if tab == CLUTTER else found
        suggestions = self.suggestions()
        return [p for p in self._pending if not p.user_override and suggestions[p.id].check]

    def _in_view(self, tab: str) -> list[Photo]:
        """The photos of a tab that are shown: all, or those of one person."""
        photos = self._in_tab(tab)
        if not self._person:
            return photos
        return [p for p in photos if self._person in self._people.get(p.id, {}).values()]

    def _beside_kept(self, photos: list[Photo]) -> list[Photo]:
        """Put the shot that was kept in front of the ones that nearly were."""
        by_kept: dict[str, list[Photo]] = {}
        for photo in photos:
            better = self._better(photo.id)
            by_kept.setdefault((better or photo).id, []).append(photo)
        shown = []
        for kept_id, close in by_kept.items():
            if close[0].id != kept_id and self._by_id[kept_id] not in close:
                shown.append(self._by_id[kept_id])
            shown.extend(close)
        return shown

    def _show_tab(self, tab: str) -> None:
        """Fill the grid. Photos the user changes stay put until the next time."""
        self._tab = tab
        self._tab_buttons[tab].setChecked(True)
        self._tab_hint.setText(
            f"Only photos with {self._person}. Click the name again to see all of them. "
            "“Sort my photos” always sorts everything." if self._person
            else _ASIDE_FAMILY_HINT if tab == ASIDE and self.only_family() else _TAB_TEXT[tab][1])
        photos = self._in_view(tab)
        if tab == CHECK:
            photos = self._beside_kept(photos)
        self._grid.set_photos(photos)
        self._empty.setText(f"No photos of {self._person} here." if self._person else _TAB_EMPTY[tab])
        self._body.setCurrentIndex(0 if photos else 1)
        self._refresh_counts()

    def _refresh_counts(self) -> None:
        kept = [p for p in self._pending if p.verdict == Verdict.KEEP]
        aside = self._in_tab(ASIDE) + self._in_tab(CLUTTER)
        left = len(self._pending) - len(kept) - len(aside)
        self._headline.setText(f"Keeping {len(kept):,} of {self._everything(len(self._pending))}")
        parts = [f"{len(aside):,} set aside ({_format_bytes(sum(p.file_size or 0 for p in aside))})"]
        if left:
            parts.append(f"{left:,} not decided, staying where {'it is' if left == 1 else 'they are'}")
        self._subline.setText(" · ".join(parts) + f". Nothing has moved yet.{self._number_note()}")
        for tab, button in self._tab_buttons.items():
            button.setText(f"{_TAB_TEXT[tab][0]}  {len(self._in_view(tab)):,}")
        self._tab_buttons[CLUTTER].setVisible(any(self._is_clutter(p) for p in self._pending))
        for amount, button in self._amount_buttons.items():
            suggestions = self._by_amount.get(amount, {})
            keeps = sum((p.verdict if p.user_override else suggestions[p.id].verdict) == Verdict.KEEP
                        for p in self._pending)
            button.setText(f"{_AMOUNT_TEXT[amount][0]}  {keeps:,}")
            button.setChecked(self._numbered is None and amount == self._amount)
        self._number_btn.setChecked(self._numbered is not None)
        self._number.setVisible(self._numbered is not None)
        self._sort_btn.setEnabled(bool(kept or aside))
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        ids = self._grid.selected_ids()
        self._open_btn.setEnabled(bool(ids))
        self._compare_btn.setEnabled(len(ids) == 1 and self._better(ids[0]) is not None)
        self._swap_btn.setEnabled(len(ids) == 1 and self._can_swap(ids[0]) is not None)
        self._undo_btn.setEnabled(bool(self._undo))
        if len(ids) > 1:
            text = f"{len(ids):,} selected. K keeps, A sets aside."
        elif ids:
            swap = " S keeps it instead of the kept shot." if self._swap_btn.isEnabled() else ""
            text = f"{self._by_id[ids[0]].filename}. K keeps, A sets aside.{swap}"
        else:
            text = "Click a photo to select it, double-click to view it large."
        self._selection_label.setText(text)

    def _has_videos(self) -> bool:
        return any(p.is_video for p in self._photos)

    def _everything(self, n: int) -> str:
        return f"{n:,} photos and videos" if n > 1 and self._has_videos() else _count(n)

    def _first_selected(self) -> str:
        ids = self._grid.selected_ids()
        return ids[0] if ids else ""

    def _find_moments(self) -> None:
        self._moments = {}
        for photo_id, suggestion in self.suggestions().items():
            if suggestion.better_photo_id:
                self._moments.setdefault(suggestion.better_photo_id, []).append(photo_id)

    def _better(self, photo_id: str) -> Optional[Photo]:
        """The shot kept instead of this one: the app's pick, or the one the user chose over it."""
        suggestion = self.suggestions().get(photo_id)
        if suggestion is None:
            return None
        pick = suggestion.better_photo_id or photo_id
        others = [self._by_id[i] for i in (pick, *self._moments.get(pick, ())) if i != photo_id and i in self._by_id]
        kept = next((p for p in others if p.verdict == Verdict.KEEP), None)
        return kept or (self._by_id.get(pick) if pick != photo_id else None)

    def _can_swap(self, photo_id: str) -> Optional[Photo]:
        """The kept shot this one could take the place of. Not one that was sorted already."""
        photo, better = self._by_id.get(photo_id), self._better(photo_id)
        if photo is None or better is None or photo.verdict == Verdict.KEEP or better.verdict != Verdict.KEEP:
            return None
        return better if better.id in self._pending_ids else None

    # ── changing decisions ──
    def _choose_amount(self, amount: Amount) -> None:
        if amount == self._amount and self._numbered is None:
            return
        self._number_wait.stop()
        self._amount, self._numbered = amount, None
        self._follow_suggestions()
        self.amount_changed.emit(amount.value)
        self.count_changed.emit(0)

    def _usual_number(self) -> int:
        """A number to start from: enough for an album, and fewer than are kept now."""
        kept = sum(s.verdict == Verdict.KEEP and not self._by_id[i].is_video
                   for i, s in self._by_amount.get(self._amount, {}).items())
        return max(1, min(200, kept // 2))

    def _choose_number(self) -> None:
        if self._numbered is None:
            self._keep_number()
        self._number.setFocus()
        self._number.selectAll()

    def _keep_number(self) -> None:
        self._number_wait.stop()
        self._numbered = suggest_number(self._photos, self._number.value(), self._family)
        self._follow_suggestions()
        self.count_changed.emit(self._number.value())

    def _number_note(self) -> str:
        """What the user should know about the number they chose."""
        if self._numbered is None:
            return ""
        if self._numbered.possible < self._number.value():
            return f" Only {_count(self._numbered.possible)} are good enough to keep."
        if self._numbered.events > self._number.value():
            return f" That is fewer than the {self._numbered.events:,} events, so some events have none."
        return ""

    def _follow_suggestions(self) -> None:
        self._find_moments()
        apply_suggestions(self._pending, self.suggestions())
        self._show_tab(self._tab)
        self.review_state_changed.emit()

    def _toggle(self, ids: list[str]) -> None:
        """Flip one photo, or bring a mixed selection to the same side."""
        all_kept = all(self._by_id[i].verdict == Verdict.KEEP for i in ids)
        self._decide(ids, Verdict.ARCHIVE if all_kept else Verdict.KEEP)

    def _decide(self, ids: list[str], verdict: Verdict) -> None:
        photos = [self._by_id[i] for i in ids]
        before = {p.id: (p.verdict, p.user_override) for p in photos}
        for photo in photos:
            photo.verdict, photo.user_override = verdict, True
        self._remember(before)

    def _swap(self, photo_id: str) -> None:
        """Keep this shot instead of the one kept for its moment, as one change."""
        better = self._can_swap(photo_id)
        if better is None:
            return
        pair = ((self._by_id[photo_id], Verdict.KEEP), (better, Verdict.ARCHIVE))
        before = {p.id: (p.verdict, p.user_override) for p, _ in pair}
        for photo, verdict in pair:
            photo.verdict, photo.user_override = verdict, True
        self._remember(before)

    def _remember(self, before: dict[str, tuple[Verdict, bool]]) -> None:
        """Make a change undoable, redraw it and have it saved."""
        changed = {i: state for i, state in before.items()
                   if state != (self._by_id[i].verdict, self._by_id[i].user_override)}
        if not changed:
            return
        self._undo.append(changed)
        self._after_change(changed)

    def undo_last_change(self) -> None:
        if not self._undo:
            return
        before = self._undo.pop()
        suggestions = self.suggestions()
        for photo_id, (verdict, override) in before.items():
            photo = self._by_id[photo_id]
            # The amount may have been changed since: an undecided photo follows it.
            photo.verdict = verdict if override else suggestions[photo_id].verdict
            photo.user_override = override
        self._after_change(before)

    def _after_change(self, ids: Iterable[str]) -> None:
        for photo_id in ids:
            self._grid.refresh(photo_id)
        self._refresh_counts()
        changed = [self._by_id[i] for i in ids]
        what = changed[0].filename if len(changed) == 1 else _count(len(changed))
        sides = {theme.VERDICT_LABEL[p.verdict] for p in changed}
        theme.announce(self, f"{what}: {sides.pop() if len(sides) == 1 else 'changed'}. {self._headline.text()}")
        self.review_state_changed.emit()

    # ── looking closer ──
    def _open_viewer(self, photo_id: str) -> None:
        photos = self._grid.photos()
        start = next((i for i, p in enumerate(photos) if p.id == photo_id), None)
        if start is None:
            return
        viewer = PhotoViewer(photos, start, on_verdict=lambda photo, verdict: self._decide([photo.id], verdict),
                             on_undo=self.undo_last_change, parent=self, reason_for=self._reason,
                             names_for=lambda photo: self._people.get(photo.id, {}),
                             on_swap=lambda photo: self._swap(photo.id))
        viewer.exec()
        self._grid.select(viewer.current_photo().id)

    def _compare(self, photo_id: str) -> None:
        better = self._better(photo_id)
        if better is None:
            return
        pair = [better, self._by_id[photo_id]]
        before = {p.id: (p.verdict, p.user_override) for p in pair}
        CompareDialog(pair, self, reasons={p.id: self._reason(p) for p in pair}, names=self._people,
                      groups=self._same_person).exec()
        self._remember(before)
