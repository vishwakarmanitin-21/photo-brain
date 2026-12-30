"""The final check: PhotoBrain has decided on every photo, the user accepts it.

This is the first screen after a scan. Everything is decided already, so doing nothing
is accepting; the user only clicks where the app is wrong. To see that at a glance,
similar shots stand side by side with the kept one marked, and what the app is not
sure of comes first (UX-32). Every photo is in exactly one of the lists.
Widgets only: deciding is app.core.auto_shortlist, moving files is the main window.
"""
from collections import Counter
from typing import Iterable, Mapping, Optional

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu, QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from app.core.auto_shortlist import (
    EXACT_COPY, Amount, Numbered, Suggestion, apply_suggestions, explain, suggest, suggest_number,
)
from app.core.family import FamilyMatch
from app.core.models import Cluster, Face, Photo, Verdict
from app.core.moments import Moment, describe, group_moments
from app.ui import theme
from app.ui.compare_dialog import CompareDialog
from app.ui.dialogs import ShortcutsHelpDialog, _format_bytes, ask
from app.ui.moment_rows import MomentRows
from app.ui.photo_grid import PhotoGrid
from app.ui.photo_viewer import PhotoViewer
from app.ui.wrap_layout import WrapLayout

_AMOUNT_TEXT = {
    Amount.MORE: ("Keep more", "Sets aside only near-identical shots taken seconds apart"),
    Amount.BALANCED: ("Balanced", "Keeps the best shot of each moment and sets aside faulty ones"),
    Amount.BEST: ("Only the best", "Keeps only the strongest shots, at least one from every event"),
}

ZOOMS = (75, 90, 100, 110, 125, 150, 175, 200)      # percent

SHOTS, KEEPING, ASIDE, CLUTTER = "shots", "keeping", "aside", "clutter"
_TAB_TEXT = {
    SHOTS: ("Similar shots", "Green is kept. Click a better shot to keep that one, double-click to see it large."),
    KEEPING: ("Single photos kept", "No similar shots of these. Click Keep to set one aside instead, double-click to see it large."),
    ASIDE: ("Others set aside", "Faulty shots and copies. They go to a separate folder; nothing is deleted."),
    CLUTTER: ("Not photos", "Screenshots, documents and forwarded graphics, the least certain first. They move to a folder "
                            "of their own, 06_NOT_PHOTOS. To keep them all, press Ctrl+A and then K."),
}
_ASIDE_FAMILY_HINT = "Mostly photos without your family. They go to a separate folder; nothing is deleted."
_TAB_EMPTY = {
    SHOTS: "There are no similar shots to choose from.",
    KEEPING: "No single photos are being kept.",
    ASIDE: "No other photos are being set aside.",
    CLUTTER: "You are keeping all of them.",
}

KEYS = [
    ("↓  ↑", "Next or previous moment, or row of photos"),
    ("←  →", "Next or previous photo"),
    ("Space", "Keep this shot instead; for a single photo: keep it or set it aside"),
    ("1 to 9", "Keep that shot of the moment"),
    ("K", "Keep this photo too"),
    ("A", "Set this photo aside"),
    ("C", "Compare the shots of the moment large"),
    ("Enter", "See the photo large"),
    ("Ctrl+Z", "Undo your last change"),
    ("Ctrl+F", "Find a photo by its file name"),
    ("Ctrl +  −  0", "Everything larger, smaller, the usual size"),
]


def _count(n: int, noun: str = "photo") -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


class FinalCheckView(theme.ThemedWidget):
    apply_requested = Signal()
    undo_requested = Signal()           # put the sorted photos back
    home_requested = Signal()
    open_kept_requested = Signal()
    copy_requested = Signal()           # copy photos to another folder
    free_space_requested = Signal()     # set-aside photos to the Recycle Bin
    review_state_changed = Signal()     # something to save
    amount_changed = Signal(str)
    count_changed = Signal(int)         # how many photos to keep; 0: no number
    zoom_changed = Signal(int)          # percent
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
        self._wanted = ""                       # and only those with this in the file name
        self._rows_of: list[Moment] = []        # similar shots, shown side by side
        self._in_rows: set[str] = set()         # the photos in them
        self._copies: set[str] = set()          # exact copies of those, listed apart
        self._tab = ""
        self._zoom = 100        # percent, of everything on this screen
        self._turned = 0        # how far the wheel was turned with Ctrl held down
        self._undo: list[dict[str, tuple[Verdict, bool]]] = []
        self._picked = ""       # the shot the last click changed something for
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
        self._subline.setWordWrap(True)     # leaves room for larger texts
        words.addWidget(self._headline)
        words.addWidget(self._subline)
        top.addLayout(words, 1)
        self._choices_btn = self.button("", theme.style_secondary, "Choose whose photos to keep, and how many")
        self._choices_btn.setCheckable(True)
        self._choices_btn.toggled.connect(self._show_choices)
        self._more_btn = self.button("More", theme.style_secondary, "Things you rarely need here")
        more = QMenu(self._more_btn)
        more.setToolTipsVisible(True)
        for text, tip, on_click in (
            ("Find a photo by name…\tCtrl+F", "Show only the photos with this in their file name", self.start_finding),
            ("Copy to a folder…", "Copies the photos you keep, or your family's, to another folder. These stay where they are.",
             self.copy_requested.emit),
            ("Keyboard shortcuts\tF1", "What the keys do on this screen", self._show_keys),
        ):
            action = more.addAction(text)
            action.setToolTip(tip)
            action.triggered.connect(lambda _=False, do=on_click: do())
        self._undo_sort = more.addAction("Put photos back")
        self._undo_sort.setToolTip("Move the photos sorted earlier back to where they were")
        self._undo_sort.triggered.connect(lambda _=False: self.undo_requested.emit())
        self._more_btn.setMenu(more)
        self._home_btn = self.button("Home", theme.style_link, "Back to choosing a folder. Your choices are saved.")
        self._home_btn.clicked.connect(self.home_requested.emit)
        for button in (self._choices_btn, self._more_btn, self._home_btn):
            top.addWidget(button, 0, Qt.AlignTop)
        layout.addLayout(top)

        self._choices_box = QWidget()
        choices = WrapLayout(8)
        self._choices_box.setLayout(choices)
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
        self._choices_box.setVisible(False)
        layout.addWidget(self._choices_box)
        layout.addWidget(self._build_find_row())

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
        tabs.addSpacing(8)
        self._smaller_btn = self.button("−", theme.style_secondary, "Make everything smaller (Ctrl and −, or Ctrl and the wheel)")
        self._smaller_btn.setAccessibleName("Make everything smaller")
        self._smaller_btn.clicked.connect(lambda: self._zoom_step(-1))
        self._usual_btn = self.button("100%", theme.style_link, "Back to the usual size (Ctrl+0)")
        self._usual_btn.clicked.connect(lambda: self._choose_zoom(100))
        self._larger_btn = self.button("+", theme.style_secondary, "Make everything larger (Ctrl and +, or Ctrl and the wheel)")
        self._larger_btn.setAccessibleName("Make everything larger")
        self._larger_btn.clicked.connect(lambda: self._zoom_step(1))
        for button in (self._smaller_btn, self._usual_btn, self._larger_btn):
            tabs.addWidget(button, 0, Qt.AlignVCenter)
        layout.addLayout(tabs)

        self._rows = MomentRows(self._reason, self._is_unsure_moment)
        self._rows.keep_only_requested.connect(self._keep_only)
        self._rows.keep_all_requested.connect(self._keep_all)
        self._rows.compare_requested.connect(self._compare)
        self._rows.look_requested.connect(self._look)
        self._grid = PhotoGrid(self._reason, self._is_unsure)
        for photos in (self._rows, self._grid):
            photos.toggle_requested.connect(self._toggle)
            photos.verdict_requested.connect(self._decide)
            photos.open_requested.connect(self._open_viewer)
            photos.selection_changed.connect(self._refresh_actions)
            photos.viewport().installEventFilter(self)      # Ctrl and the wheel
        self._empty = self.label(theme.HEADING_PT, soft=True)
        self._empty.setAlignment(Qt.AlignCenter)
        self._body = QStackedWidget()
        for widget in (self._rows, self._grid, self._empty):
            self._body.addWidget(widget)
        layout.addWidget(self._body, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._open_btn = self.button("View large", theme.style_secondary, "See the selected photo large (Enter)")
        self._open_btn.clicked.connect(lambda: self._open_viewer(self._first_selected()))
        self._undo_btn = self.button("Undo", theme.style_secondary, "Undo your last change (Ctrl+Z)")
        self._undo_btn.clicked.connect(self.undo_last_change)
        self._selection_label = self.label(theme.SMALL_PT, soft=True)
        self._selection_label.setWordWrap(True)
        self._selection_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)    # gives way in a narrow window
        for widget in (self._open_btn, self._undo_btn):
            bottom.addWidget(widget)
        bottom.addSpacing(6)
        bottom.addWidget(self._selection_label, 1)
        self._sort_btn = self.button("Accept and sort", theme.style_primary,
                                      "Moves the photos into folders. You can put them back afterwards.")
        self._sort_btn.clicked.connect(self.apply_requested.emit)
        bottom.addWidget(self._sort_btn)
        layout.addLayout(bottom)

        for keys, action in (
            ((QKeySequence.Undo,), self.undo_last_change),
            (("Ctrl++", "Ctrl+="), lambda: self._zoom_step(1)),
            (("Ctrl+-",), lambda: self._zoom_step(-1)),
            (("Ctrl+0",), lambda: self._choose_zoom(100)),
            (("Ctrl+F",), self.start_finding),
            (("F1",), self._show_keys),
        ):
            for key in keys:
                self._shortcut(key, page, action)
        self._stop_key = self._shortcut("Esc", page, self._stop_finding)
        self._stop_key.setEnabled(False)
        self._check_page = page
        return page

    @staticmethod
    def _shortcut(key, page: QWidget, action) -> QShortcut:
        shortcut = QShortcut(QKeySequence(key), page)
        shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        shortcut.activated.connect(action)
        return shortcut

    # ── finding a photo by name ──
    def _build_find_row(self) -> QWidget:
        self._find_box = QWidget()
        row = QHBoxLayout(self._find_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self.label(text="Find:"))
        self._find_field = self.styled(QLineEdit(), theme.style_field)
        self._find_field.setPlaceholderText("Part of the file name, for example 20261108")
        self._find_field.setAccessibleName("Find a photo by its file name")
        self._find_field.setMinimumWidth(320)
        self._find_wait = QTimer(self)      # looks once, when the typing pauses
        self._find_wait.setSingleShot(True)
        self._find_wait.setInterval(200)
        self._find_wait.timeout.connect(self._find)
        self._find_field.textChanged.connect(lambda _: self._find_wait.start())
        self._find_field.returnPressed.connect(self._go_to_found)
        row.addWidget(self._find_field)
        self._find_note = self.label(theme.SMALL_PT, soft=True)
        row.addWidget(self._find_note)
        row.addStretch(1)
        stop = self.button("Show all photos", theme.style_link, "Stop searching (Esc)")
        stop.clicked.connect(self._stop_finding)
        row.addWidget(stop)
        self._find_box.setVisible(False)
        return self._find_box

    def start_finding(self) -> None:
        self._find_box.setVisible(True)
        self._stop_key.setEnabled(True)
        self._find_field.setFocus()
        self._find_field.selectAll()

    def _find(self) -> None:
        """Show only the photos with this in their name, the first one marked."""
        self._find_wait.stop()
        self._wanted = self._find_field.text().strip().casefold()
        self._show_narrowed()
        found = [p for p in self._pending if self._shows(p)] if self._wanted else []
        self._find_note.setText("" if not self._wanted else f"{_count(len(found), 'file' if any(p.is_video for p in found) else 'photo')} found"
                                if found else "Nothing found")
        theme.announce(self._find_field, self._find_note.text())
        first = next((p for p in self._list().photos() if self._shows(p)), None) if found else None
        if first is not None:
            self._list().select(first.id)

    def _go_to_found(self) -> None:
        self._find()
        if self._list().photos():
            self._list().setFocus()

    def _forget_search(self) -> None:
        self._find_wait.stop()
        self._find_field.blockSignals(True)
        self._find_field.clear()
        self._find_field.blockSignals(False)
        self._find_note.setText("")
        self._wanted = ""
        self._find_box.setVisible(False)
        self._stop_key.setEnabled(False)

    def _stop_finding(self) -> None:
        """Show everything again, still at the photo that was found."""
        selected = self._first_selected()
        self._forget_search()
        self._show_tab(self._tab)
        if selected:
            self._list().select(selected)
        self._list().setFocus()

    def _show_keys(self) -> None:
        ask(ShortcutsHelpDialog(KEYS, self))

    # ── the size of everything ──
    def zoom(self) -> int:
        return self._zoom

    def set_zoom(self, percent: int) -> None:
        """Pictures, texts and buttons in this size."""
        self._zoom = min(ZOOMS, key=lambda z: abs(z - percent))
        self._rows.set_zoom(self._zoom / 100)
        self._grid.set_zoom(self._zoom / 100)
        self._zoom_texts()
        self._usual_btn.setText(f"{self._zoom}%")
        self._smaller_btn.setEnabled(self._zoom > ZOOMS[0])
        self._larger_btn.setEnabled(self._zoom < ZOOMS[-1])

    def _zoom_texts(self) -> None:
        """The buttons and texts around the pictures, as large as chosen but no larger
        than the window has room for."""
        for percent in [z for z in reversed(ZOOMS) if z <= self._zoom]:
            self._text_zoom = percent / 100
            self._check_page.setFont(theme.zoomed_font(self._text_zoom))
            self.apply_styles()
            if percent <= 100 or self._needed_width() <= self.width():
                break
        self._set_least_width()

    def _needed_width(self) -> int:
        """For what is on this screen now. Layouts remember the texts of before until
        the next round of events, so they are told to look again."""
        def forget(layout: QLayout) -> None:
            for place in range(layout.count()):
                item = layout.itemAt(place)
                inner = item.layout() or (item.widget().layout() if item.widget() else None)
                if inner is not None:
                    forget(inner)
            layout.invalidate()

        forget(self._pages.layout())
        return self._pages.minimumSizeHint().width()

    def _set_least_width(self) -> None:
        """As narrow as in the usual size: larger texts never force the window wider."""
        self.setMinimumWidth(round(self._needed_width() / max(1.0, self._text_zoom)))

    def _choose_zoom(self, percent: int) -> None:
        if percent != self._zoom:
            self.set_zoom(percent)
            self.zoom_changed.emit(self._zoom)
            theme.announce(self, f"{self._zoom} percent")

    def _zoom_step(self, step: int) -> None:
        self._choose_zoom(ZOOMS[max(0, min(len(ZOOMS) - 1, ZOOMS.index(self._zoom) + step))])

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            self._turned += event.angleDelta().y()
            if abs(self._turned) >= 120:
                self._zoom_step(1 if self._turned > 0 else -1)
                self._turned = 0
            return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._zoom > 100 and event.size().width() != event.oldSize().width():
            self._zoom_texts()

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
        for photo in self._pending:
            if photo.verdict == Verdict.DELETE:     # marked in an older version: nothing is deleted from here
                photo.verdict = Verdict.ARCHIVE
        self._forget_search()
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
        self._undo_sort.setVisible(can_undo)
        self._show_whose()
        if not same_folder:
            self._tab = ""
        self._grid.forget_pictures()
        self._rows.forget_pictures()
        apply_suggestions(self._pending, self.suggestions())

        moving = any(p.verdict != Verdict.REVIEW for p in self._pending)
        if can_undo and not moving:
            self._show_done()
            theme.announce(self, f"{self._done_title.text()}. {self._done_text.text()}")
            return
        self._pages.setCurrentIndex(0)
        self._show_tab(self._tab or self._first_tab())
        self._list().setFocus()
        theme.announce(self, f"{self._headline.text()}. {self._subline.text()}")

    def offer_family(self, possible: bool, nobody_recognised: bool = False) -> None:
        """Whether this folder can be searched for the user's family, and whether that
        was tried without finding anyone (then everybody's photos are kept)."""
        self._people_box.setVisible(possible)
        self._people_note.setText("Nobody from your family was recognised here." if nobody_recognised else "")
        self._people_note.setVisible(nobody_recognised)
        if nobody_recognised:
            self._choices_btn.setChecked(True)      # or the note would not be seen

    def tell_apart(self, numbers: Mapping[str, Mapping[Face, int]]) -> None:
        """By photo, a number for each face that is the same in all photos of one person."""
        self._same_person = numbers
        self._rows.know_people(self._people, numbers)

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
        self._rows.know_people(self._people, self._same_person)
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
            self.apply_style(button)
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
        self._show_narrowed()

    def _show_narrowed(self) -> None:
        """Show what was asked for: in this list, or in the first that has some of it."""
        here = not (self._person or self._wanted) or self._in_view(self._tab)
        self._show_tab(self._tab if here else next((tab for tab in _TAB_TEXT if self._in_view(tab)), self._tab))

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
        self._forget_search()
        self._rows_of, self._in_rows = [], set()
        self._rows.set_moments([])
        self._rows.forget_pictures()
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
        return self._list().photos()

    def amount(self) -> Amount:
        return self._amount

    def on_thumb_ready(self, photo_id: str, _path: str) -> None:
        self._list().picture_changed(photo_id)

    # ── what is shown ──
    def suggestions(self) -> dict[str, Suggestion]:
        return self._numbered.suggestions if self._numbered is not None else self._by_amount.get(self._amount, {})

    def _list(self):
        """What is on screen: the rows of similar shots, or the grid of single photos."""
        return self._rows if self._tab == SHOTS else self._grid

    def _reason(self, photo: Photo) -> str:
        suggestion = self.suggestions().get(photo.id)
        reason = explain(photo, suggestion)
        if suggestion is None or reason != suggestion.reason:
            return reason
        if photo.id in self._copies:
            return EXACT_COPY
        return describe(photo, suggestion, self._by_id.get(suggestion.better_photo_id or ""), self._family)

    def _is_unsure(self, photo: Photo) -> bool:
        """Whether the user should look: the app is not sure and they have not decided."""
        return self.suggestions()[photo.id].check and not photo.user_override and photo.id not in self._copies

    @staticmethod
    def _is_unsure_moment(moment: Moment) -> bool:
        return moment.unsure and not any(p.user_override for p in moment.shots)

    def _to_check(self, tab: str, everything: bool = False) -> int:
        """How many of a list the user should look at: of those shown, or of all."""
        if tab == SHOTS:
            return sum(map(self._is_unsure_moment, self._rows_of if everything else self._moments_in_view()))
        return sum(map(self._is_unsure, self._in_tab(tab) if everything else self._in_view(tab)))

    def _first_tab(self) -> str:
        """Where the user's look is needed most."""
        return next((tab for tab in _TAB_TEXT if self._to_check(tab)),
                    next((tab for tab in (SHOTS, CLUTTER) if self._in_tab(tab)), KEEPING))

    def _is_clutter(self, photo: Photo) -> bool:
        return self.suggestions()[photo.id].clutter

    def _in_tab(self, tab: str) -> list[Photo]:
        """The photos of a list. Every photo is in exactly one."""
        if tab == SHOTS:
            return [p for m in self._rows_of for p in m.shots]
        alone = [p for p in self._pending if p.id not in self._in_rows]
        if tab == KEEPING:
            found = [p for p in alone if p.verdict == Verdict.KEEP]
        else:
            found = [p for p in alone if p.verdict != Verdict.KEEP and self._is_clutter(p) == (tab == CLUTTER)]
        if tab == CLUTTER:
            return sorted(found, key=lambda p: (p.clutter, p.filepath))
        return sorted(found, key=lambda p: not self._is_unsure(p))

    def _shows(self, photo: Photo) -> bool:
        """Whether a photo is one of those asked for, by person and by name."""
        return ((not self._person or self._person in self._people.get(photo.id, {}).values())
                and (not self._wanted or self._wanted in photo.filename.casefold()))

    def _in_view(self, tab: str) -> list[Photo]:
        """The photos of a list that are shown: all, or only those asked for."""
        if tab == SHOTS:
            return [p for m in self._moments_in_view() for p in m.shots]
        return [p for p in self._in_tab(tab) if self._shows(p)]

    def _moments_in_view(self) -> list[Moment]:
        return [m for m in self._rows_of if any(map(self._shows, m.shots))]

    def _show_tab(self, tab: str) -> None:
        """Fill the list. Photos the user changes stay put until the next time."""
        self._tab = tab
        self._tab_buttons[tab].setChecked(True)
        self._tab_hint.setText(
            f"Only photos with “{self._find_field.text().strip()}” in their name. “Accept and sort” always sorts everything."
            if self._wanted else
            f"Only photos with {self._person}. Click the name again to see all of them. "
            "“Accept and sort” always sorts everything." if self._person
            else _ASIDE_FAMILY_HINT if tab == ASIDE and self.only_family() else _TAB_TEXT[tab][1])
        photos = self._in_view(tab)
        if tab == SHOTS:
            self._rows.set_moments(self._moments_in_view())
        else:
            self._grid.set_photos(photos)
        self._empty.setText("Nothing here has this in its name." if self._wanted
                            else f"No photos of {self._person} here." if self._person else _TAB_EMPTY[tab])
        self._body.setCurrentWidget(self._list() if photos else self._empty)
        self._refresh_counts()

    def _refresh_counts(self) -> None:
        kept = [p for p in self._pending if p.verdict == Verdict.KEEP]
        aside = [p for p in self._pending if p.verdict == Verdict.ARCHIVE]
        left = len(self._pending) - len(kept) - len(aside)
        self._headline.setText(f"Keeping {len(kept):,} of {self._everything(len(self._pending))}")
        checks = {tab: self._to_check(tab) for tab in _TAB_TEXT}
        look = (sum(self._to_check(tab, everything=True) for tab in _TAB_TEXT) if self._person or self._wanted
                else sum(checks.values()))
        parts = [f"{look:,} {'is' if look == 1 else 'are'} worth a quick look, the rest is decided" if look
                 else "Everything is decided. Accept it, or change what you like",
                 f"{len(aside):,} set aside ({_format_bytes(sum(p.file_size or 0 for p in aside))})"]
        if left:
            parts.append(f"{left:,} not decided, staying where {'it is' if left == 1 else 'they are'}")
        self._subline.setText("  ·  ".join(parts) + f"  ·  Nothing has moved yet.{self._number_note()}")
        for tab, button in self._tab_buttons.items():
            count = len(self._moments_in_view()) if tab == SHOTS else len(self._in_view(tab))
            check = f"  ·  {checks[tab]:,} to check" if checks[tab] else ""
            button.setText(f"{_TAB_TEXT[tab][0]}  {count:,}{check}")
        self._tab_buttons[SHOTS].setVisible(bool(self._rows_of))
        self._tab_buttons[CLUTTER].setVisible(any(self._is_clutter(p) for p in self._pending))
        amount = f"best {self._number.value():,}" if self._numbered is not None else _AMOUNT_TEXT[self._amount][0]
        whose = "My family" if self.only_family() else "Everyone"
        self._choices_btn.setText(f"{whose}, {amount.lower() if self._numbered is None else amount}  ▾")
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
        if self._text_zoom > 1.0 and self._needed_width() > self.width():
            self._zoom_texts()      # the numbers have grown
        else:
            self._set_least_width()

    def _refresh_actions(self) -> None:
        ids = self._list().selected_ids()
        self._open_btn.setEnabled(bool(ids))
        self._undo_btn.setEnabled(bool(self._undo))
        if len(ids) > 1:
            text = f"{len(ids):,} selected. K keeps, A sets aside."
        elif ids and self._tab == SHOTS:
            text = f"{self._by_id[ids[0]].filename}. Down arrow: next moment. 1 to 9: keep that shot. K keeps it too, A sets it aside."
        elif ids:
            text = f"{self._by_id[ids[0]].filename}. K keeps, A sets aside."
        elif self._tab == SHOTS:
            text = "Change only what looks wrong, then accept."
        else:
            text = "Click a photo to select it, double-click to view it large."
        self._selection_label.setText(text)

    def _show_choices(self, on: bool) -> None:
        self._choices_box.setVisible(on)

    def _has_videos(self) -> bool:
        return any(p.is_video for p in self._photos)

    def _everything(self, n: int) -> str:
        return f"{n:,} photos and videos" if n > 1 and self._has_videos() else _count(n)

    def _first_selected(self) -> str:
        ids = self._list().selected_ids()
        return ids[0] if ids else ""

    def _find_moments(self) -> None:
        self._moments = {}
        for photo_id, suggestion in self.suggestions().items():
            if suggestion.better_photo_id:
                self._moments.setdefault(suggestion.better_photo_id, []).append(photo_id)
        self._rows_of = group_moments(self._pending, self.suggestions())
        self._in_rows = {p.id for m in self._rows_of for p in m.shots}
        self._copies = {p.id for m in self._rows_of for p in m.copies}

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

    def _keep_only(self, moment_id: str, photo_id: str) -> None:
        """Keep this shot of a moment and no other, as one change. On the shot that is
        kept already it says that the choice is right."""
        moment = next(m for m in self._rows_of if m.id == moment_id)
        before = {p.id: (p.verdict, p.user_override) for p in moment.shots}
        for photo in moment.shots:
            if photo.id == photo_id:
                photo.verdict, photo.user_override = Verdict.KEEP, True
            elif photo.verdict == Verdict.KEEP:
                photo.verdict, photo.user_override = Verdict.ARCHIVE, True
        if self._remember(before):
            self._picked = photo_id

    def _keep_all(self, moment_id: str) -> None:
        """Keep every shot of a moment, or go back to the best one."""
        moment = next(m for m in self._rows_of if m.id == moment_id)
        if all(p.verdict == Verdict.KEEP for p in moment.shots):
            self._keep_only(moment_id, moment_id)
        else:
            self._decide([p.id for p in moment.shots], Verdict.KEEP)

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

    def _remember(self, before: dict[str, tuple[Verdict, bool]]) -> bool:
        """Make a change undoable, redraw it and have it saved. Whether there was one."""
        self._picked = ""
        changed = {i: state for i, state in before.items()
                   if state != (self._by_id[i].verdict, self._by_id[i].user_override)}
        if not changed:
            return False
        self._undo.append(changed)
        self._after_change(changed)
        return True

    def undo_last_change(self) -> None:
        self._picked = ""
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
            self._list().refresh(photo_id)
        self._refresh_counts()
        changed = [self._by_id[i] for i in ids]
        what = changed[0].filename if len(changed) == 1 else _count(len(changed))
        sides = {theme.VERDICT_LABEL[p.verdict] for p in changed}
        theme.announce(self, f"{what}: {sides.pop() if len(sides) == 1 else 'changed'}. {self._headline.text()}")
        self.review_state_changed.emit()

    # ── looking closer ──
    def _look(self, photo_id: str) -> None:
        """A shot was double-clicked: show it large. Looking decides nothing, so what
        the first of the two clicks changed is taken back."""
        if self._picked == photo_id:
            self.undo_last_change()
        self._open_viewer(photo_id)

    def _keep_text(self, photo: Photo) -> str:
        """What the main button of the large view says; nothing where it would change nothing."""
        if self._tab != SHOTS:
            return "Keep this one instead" if self._can_swap(photo.id) else ""
        if photo.verdict != Verdict.KEEP:
            return "Keep this one instead"
        if any(p.verdict == Verdict.KEEP for p in self._rows.shots_beside(photo.id) if p.id != photo.id):
            return "Keep only this one"
        return "" if photo.user_override else "Yes, keep this one"

    def _keep_instead(self, photo: Photo) -> None:
        if self._tab == SHOTS:
            self._keep_only(self._rows.shots_beside(photo.id)[0].id, photo.id)
        else:
            self._swap(photo.id)

    def _open_viewer(self, photo_id: str) -> None:
        photos = self._list().photos()
        start = next((i for i, p in enumerate(photos) if p.id == photo_id), None)
        if start is None:
            return
        viewer = PhotoViewer(photos, start, on_verdict=lambda photo, verdict: self._decide([photo.id], verdict),
                             on_undo=self.undo_last_change, parent=self, reason_for=self._reason,
                             names_for=lambda photo: self._people.get(photo.id, {}),
                             on_swap=self._keep_instead, swap_text=self._keep_text,
                             shots_of=(lambda photo: self._rows.shots_beside(photo.id)) if self._tab == SHOTS else None)
        ask(viewer)
        self._list().select(viewer.current_photo().id)

    def _compare(self, photo_ids: list[str]) -> None:
        photos = [self._by_id[i] for i in photo_ids]
        before = {p.id: (p.verdict, p.user_override) for p in photos}
        ask(CompareDialog(photos, self, reasons={p.id: self._reason(p) for p in photos}, names=self._people,
                          groups=self._same_person))
        self._remember(before)
