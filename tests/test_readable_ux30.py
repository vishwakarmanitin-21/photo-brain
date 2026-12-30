"""UX-30: every text can be read in light, dark and high contrast, and every control has a
name a screen reader can say. Measured on the screens as they are drawn."""
import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests import private_profile  # noqa: F401  (never the user's real family)

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QColor, QImage, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QAbstractSpinBox, QApplication, QCheckBox, QLabel, QPushButton, QRadioButton,
    QStyle, QStyleOptionButton, QWidget,
)

from app.core.arrange import Arrange
from app.core.auto_shortlist import Amount
from app.core.models import Face, Verdict
from app.ui import theme
from app.ui.compare_dialog import CompareDialog
from app.ui.copy_dialog import CopyDialog
from app.ui.dialogs import (
    ApplyConfirmDialog, FreeSpaceDialog, SettingsDialog, ShortcutsHelpDialog, UndoResultDialog,
)
from app.ui.final_check_view import FinalCheckView
from app.ui.people_dialog import PeopleDialog
from app.ui.photo_viewer import PhotoViewer
from app.ui.review_view import REVIEW_SHORTCUTS, ReviewView
from app.ui.scan_view import ScanView
from app.ui.setup_view import SetupView
from tests.test_family import Crowd
from tests.test_final_check import _clusters, _library

_ENOUGH = 4.5       # WCAG AA for ordinary text


def _palette(window, base, text, button=None, highlight="#1F6FEB", highlighted="#ffffff") -> QPalette:
    palette = QPalette(QColor(button or window), QColor(window))
    for role, color in ((QPalette.WindowText, text), (QPalette.Text, text), (QPalette.ButtonText, text),
                        (QPalette.Base, base), (QPalette.AlternateBase, window), (QPalette.Window, window),
                        (QPalette.Highlight, highlight), (QPalette.HighlightedText, highlighted),
                        (QPalette.Link, text), (QPalette.ToolTipBase, base), (QPalette.ToolTipText, text)):
        palette.setColor(role, QColor(color))
    return palette


# Windows' own themes: light, dark, and the contrast themes "Night sky"-like and "Desert"-like.
_THEMES = {
    "light": (_palette("#f0f0f0", "#ffffff", "#000000"), False),
    "dark": (_palette("#1e1e1e", "#2d2d2d", "#ffffff"), False),
    "contrast, black": (_palette("#000000", "#000000", "#ffffff", highlight="#d6b4fd", highlighted="#2b2b2b"), True),
    "contrast, white": (_palette("#fffaef", "#fffaef", "#3d3d3d", highlight="#903909", highlighted="#fff5e3"), True),
}


def _luminance(rgb: np.ndarray) -> np.ndarray:
    c = rgb / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return c @ np.array([0.2126, 0.7152, 0.0722])


def _drawn_contrast(widget: QWidget, area=None) -> float:
    """Between a widget's background and the text on it, as drawn, three times as large
    so that thin strokes keep their colour."""
    window = widget.window()
    image = QImage(widget.size() * 3, QImage.Format_RGB32)
    image.setDevicePixelRatio(3)
    image.fill(window.palette().color(QPalette.Window))
    widget.render(image)
    pixels = np.frombuffer(image.bits(), np.uint32).reshape(image.height(), image.width()) & 0xFFFFFF
    if area is not None:
        x, y, width, height = (3 * v for v in area.getRect())
        return _contrast(pixels[y:y + height, x:x + width])
    edge = 15       # not a button's frame
    pixels = pixels[edge:-edge, edge:-edge] if min(pixels.shape) > 3 * edge else pixels
    return _contrast(pixels)


def _contrast(pixels: np.ndarray) -> float:
    colors, counts = np.unique(pixels, return_counts=True)
    light = _luminance(np.stack([colors >> 16, colors >> 8 & 255, colors & 255], axis=1))
    back = light[counts.argmax()]
    return float(np.max((np.maximum(light, back) + 0.05) / (np.minimum(light, back) + 0.05)))


class ReadableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.style, cls.usual = cls.app.style().objectName(), QPalette(cls.app.palette())
        cls.app.setStyle("Fusion")

    @classmethod
    def tearDownClass(cls):
        cls.app.setPalette(cls.usual)
        cls.app.setStyle(cls.style)

    @contextmanager
    def _theme(self, name):
        palette, contrast = _THEMES[name]
        self.app.setPalette(palette)
        with patch.object(theme, "high_contrast", return_value=contrast):
            yield

    def _screens(self):
        """Every screen and window, one after the other, filled with something."""
        photos = _library()
        photos[2].verdict = Verdict.DELETE
        photos[1].faces, photos[1].face_count = (Face(0.4, 0.2, 0.2, 0.3, True, 90.0, 0.1, 0.5, 0.9),), 1
        photos[0].faces, photos[0].face_count = (Face(0.4, 0.2, 0.2, 0.3, True, 90.0, 0.9, 0.5, 0.9),), 1
        clusters = _clusters(photos)
        setup = SetupView()
        setup._show_known(True)
        setup._scan_btn.setEnabled(True)
        yield "start", setup
        yield "scan", ScanView()
        check = FinalCheckView()
        check.load(photos, clusters, Amount.BALANCED, True)
        check.offer_family(True)
        yield "final check", check
        done = FinalCheckView()
        done.load(photos, _clusters(photos, {p.id for p in photos}), Amount.BALANCED, True)
        yield "sorted", done
        review = ReviewView()
        review.load_data(clusters, {c.id: [p for p in photos if p.cluster_id == c.id] for c in clusters},
                         has_undo=True, events=[])
        yield "detailed review", review
        yield "compare", CompareDialog(photos[:2], image_px=200, note="Only the first eight are shown.",
                                       reasons={p.id: "Sharper" for p in photos})
        yield "quick compare", CompareDialog(photos[:2], image_px=200, quick=True)
        yield "viewer", PhotoViewer(photos, reason_for=lambda photo: "Eyes closed")
        yield "settings", SettingsDialog()
        yield "sort", ApplyConfirmDialog(3, 2, 1, 1, last_copy_delete_count=1, delete_bytes=5)
        yield "free space", FreeSpaceDialog(3, 5_000_000, lambda: None, None)
        yield "copy", CopyDialog(photos, check.suggestions(), False, "C:/x", Arrange.EVENTS, "")
        yield "shortcuts", ShortcutsHelpDialog(REVIEW_SHORTCUTS)
        yield "put back", UndoResultDialog(3, 1)
        crowd = Crowd()
        for n in range(8):
            crowd.add("one", "two" if n % 2 else "three")
        yield "people", PeopleDialog(crowd.look(), crowd.photos)

    def _each(self):
        for name, screen in self._screens():
            screen.resize(max(screen.width(), 1250), max(screen.height(), 800))
            screen.show()
            self.app.processEvents()
            yield name, screen
            screen.close()
            screen.deleteLater()
            self.app.processEvents()

    def test_a_faint_text_is_found(self):
        with self._theme("light"):
            for color, contrast in (("#888888", 3.1), ("#666666", 5.0), ("#4CAF50", 2.4)):
                label = QLabel("Some words to read")
                self.addCleanup(label.deleteLater)
                label.setStyleSheet(f"color: {color};")
                label.show()
                self.assertAlmostEqual(contrast, _drawn_contrast(label), delta=0.1)

    def test_every_text_can_be_read_in_every_theme(self):
        faint, measured = [], 0
        for theme_name in _THEMES:
            with self._theme(theme_name):
                for name, screen in self._each():
                    for widget in screen.findChildren(QWidget):
                        if not isinstance(widget, (QLabel, QPushButton, QCheckBox)) or not widget.isVisible() \
                                or not widget.isEnabled() or widget.size().isEmpty() or not widget.text().strip():
                            continue
                        measured += 1
                        contrast = _drawn_contrast(widget)
                        if contrast < _ENOUGH - 0.05:       # what rounding of colours can cost
                            faint.append(f"{theme_name}, {name}: {widget.text()[:50]!r} {contrast:.1f}")
        self.assertGreater(measured, 400)
        self.assertEqual([], faint)

    def test_every_box_to_tick_can_be_seen_empty_and_ticked(self):
        faint, measured = [], 0
        for theme_name in _THEMES:
            with self._theme(theme_name):
                for name, screen in self._each():
                    for box in screen.findChildren(QAbstractButton):
                        if not isinstance(box, (QCheckBox, QRadioButton)) or not box.isVisible() or not box.isEnabled():
                            continue
                        option = QStyleOptionButton()
                        option.initFrom(box)
                        part = QStyle.SE_CheckBoxIndicator if isinstance(box, QCheckBox) else QStyle.SE_RadioButtonIndicator
                        area = box.style().subElementRect(part, option, box)
                        for ticked in (True, False):
                            box.setAutoExclusive(False)
                            box.blockSignals(True)
                            box.setChecked(ticked)
                            box.blockSignals(False)
                            measured += 1
                            contrast = _drawn_contrast(box, area)
                            if contrast < 3:        # WCAG for parts of controls
                                faint.append(f"{theme_name}, {name}: {box.text()!r} ticked={ticked} {contrast:.1f}")
        self.assertGreater(measured, 30)
        self.assertEqual([], faint)

    def test_every_control_has_a_name_to_say(self):
        nameless = []
        with self._theme("light"):
            for name, screen in self._each():
                for widget in screen.findChildren(QWidget):
                    if not widget.isVisible() or not widget.focusPolicy() & Qt.TabFocus:
                        continue
                    if isinstance(widget, QAbstractScrollArea) and not widget.accessibleName() \
                            and type(widget).__name__ in ("QScrollArea", "TileArea"):
                        continue        # only holds the controls
                    if isinstance(widget.parent(), QAbstractSpinBox):
                        continue        # part of a box that has a name
                    said = QAccessible.queryAccessibleInterface(widget)
                    if not said or not said.text(QAccessible.Name).strip():
                        nameless.append(f"{name}: {type(widget).__name__} {widget.objectName()}")
        self.assertEqual([], nameless)

    def test_faces_can_be_opened_with_the_keyboard(self):
        photos = _library()[:2]
        for photo in photos:
            photo.faces, photo.face_count = (Face(0.4, 0.2, 0.2, 0.3, True, 90.0, 0.9, 0.5, 0.9),), 1
        dialog = CompareDialog(photos, image_px=200)
        self.addCleanup(dialog.deleteLater)
        looked = []
        dialog._strip.face_clicked.connect(looked.append)
        tile = dialog._strip._tiles[photos[0].id][0]
        self.assertTrue(tile.focusPolicy() & Qt.TabFocus)
        QTest.keyClick(tile, Qt.Key_Return)
        self.assertEqual(1, len(looked))

    def test_what_changes_is_spoken(self):
        said = []
        view = FinalCheckView()
        self.addCleanup(view.deleteLater)
        with patch.object(QAccessible, "isActive", return_value=True), \
                patch.object(QAccessible, "updateAccessibility", side_effect=lambda event: said.append(event.message())):
            photos = _library()
            view.load(photos, _clusters(photos), Amount.BALANCED, False)
            view._decide(["weak"], Verdict.KEEP)
        self.assertIn("Keeping 2 of 4 photos", said[0])
        self.assertEqual("weak.jpg: Keep. Keeping 3 of 4 photos", said[-1])

    def test_windows_can_be_asked_again_and_again(self):
        self.assertEqual({theme.high_contrast()}, {theme.high_contrast() for _ in range(50)})

    def test_all_buttons_show_which_one_has_the_focus(self):
        for name in _THEMES:
            with self._theme(name):
                for style in (theme.style_primary, theme.style_secondary, theme.style_link, theme.style_choice,
                              theme.style_tab):
                    button = QPushButton("Words")
                    self.addCleanup(button.deleteLater)
                    style(button)
                    self.assertIsInstance(button, QAbstractButton)
                    self.assertIn(":focus", button.styleSheet())


if __name__ == "__main__":
    unittest.main()
