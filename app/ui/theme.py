"""One look for PhotoBrain's screens: colours, text sizes and buttons.

Everything is derived from the system palette, so light, dark and high-contrast
Windows themes all work. The verdict colours carry white text at 4.5:1 or better.
No screen names a colour of its own: tests/test_readable_ux30.py measures them all.
"""
import ctypes
import re
import sys
from typing import Callable

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QProgressBar, QPushButton, QRadioButton, QWidget

from app.core.models import Verdict
from app.util.paths import asset

ACCENT = "#1F6FEB"
ACCENT_HOVER = "#1A5FCC"

VERDICT_COLOR = {
    Verdict.KEEP: "#2E7D32",
    Verdict.ARCHIVE: "#A84B00",
    Verdict.DELETE: "#C62828",
    Verdict.REVIEW: "#5F6368",
}
_VERDICT_ON_DARK = {
    Verdict.KEEP: "#81C784",
    Verdict.ARCHIVE: "#FFB74D",
    Verdict.DELETE: "#FF8A80",
    Verdict.REVIEW: "#BDBDBD",
}
VERDICT_LABEL = {
    Verdict.KEEP: "Keep",
    Verdict.ARCHIVE: "Set aside",
    Verdict.DELETE: "Recycle Bin",
    Verdict.REVIEW: "Not decided",
}

TITLE_PT, HEADING_PT, BODY_PT, SMALL_PT = 20, 12, 10, 9

# The mark on what the app is not sure of: the only amber on the screen.
MARK_COLOR, ON_MARK = "#FFD54F", "#1F1F1F"
_MARK_EDGE, _MARK_EDGE_ON_DARK = "#A66F00", "#FFD54F"


class _HighContrast(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint), ("lpszDefaultScheme", ctypes.c_void_p)]


def high_contrast() -> bool:
    """Whether the user asked Windows for a contrast theme.

    Asked of Windows: Qt's QStyleHints.accessibility() works once in PySide 6.11 and
    raises "already deleted" from then on.
    """
    if sys.platform != "win32":
        return False
    state = _HighContrast(cbSize=ctypes.sizeof(_HighContrast))
    get_high_contrast, is_on = 0x0042, 0x1
    return bool(ctypes.windll.user32.SystemParametersInfoW(get_high_contrast, state.cbSize, ctypes.byref(state), 0)
                and state.dwFlags & is_on)


def accent() -> str:
    """The colour of what is chosen or has the focus: Windows' own in a contrast theme."""
    return QApplication.palette().color(QPalette.Highlight).name() if high_contrast() else ACCENT


def on_accent() -> str:
    return QApplication.palette().color(QPalette.HighlightedText).name() if high_contrast() else "#FFFFFF"


def verdict_ink(verdict: Verdict) -> str:
    """A verdict's colour for text and frames on the window, light or dark."""
    dark = QApplication.palette().color(QPalette.Window).lightness() < 128
    return (_VERDICT_ON_DARK if dark else VERDICT_COLOR)[verdict]


def mark_edge() -> str:
    """The frame around what the user should check, light or dark."""
    dark = QApplication.palette().color(QPalette.Window).lightness() < 128
    return _MARK_EDGE_ON_DARK if dark else _MARK_EDGE


def announce(widget: QWidget, text: str) -> None:
    """Have a screen reader say what changed, if one is running."""
    if text and QAccessible.isActive():
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


def muted(palette: QPalette) -> QColor:
    """Secondary text: softer than the main text, still at least 4.5:1."""
    text, back = palette.color(QPalette.WindowText), palette.color(QPalette.Window)
    share = 1.0 if high_contrast() else 0.70
    return QColor(*(round(t * share + b * (1 - share)) for t, b in (
        (text.red(), back.red()), (text.green(), back.green()), (text.blue(), back.blue()))))


def hairline(palette: QPalette) -> QColor:
    """Colour of thin borders around cards and buttons."""
    text, back = palette.color(QPalette.WindowText), palette.color(QPalette.Window)
    share = 1.0 if high_contrast() else 0.20
    return QColor(*(round(t * share + b * (1 - share)) for t, b in (
        (text.red(), back.red()), (text.green(), back.green()), (text.blue(), back.blue()))))


def zoom_style(widget: QWidget, zoom: float) -> None:
    """Enlarge every text size and distance a style has just given this widget."""
    def larger(size: re.Match) -> str:
        number, unit = float(size[1]) * zoom, size[2]
        return f"{number:.1f}pt" if unit == "pt" else f"{max(1, round(number)) if number else 0}px"

    if zoom != 1.0:
        widget.setStyleSheet(re.sub(r"(\d+)(pt|px)", larger, widget.styleSheet()))


def zoomed_font(zoom: float) -> QFont:
    font = QFont(QApplication.font())
    font.setPointSizeF(font.pointSizeF() * zoom)
    return font


def style_text(label: QLabel, size: int = BODY_PT, bold: bool = False, soft: bool = False) -> None:
    color = muted(QApplication.palette()).name() if soft else "palette(window-text)"
    label.setStyleSheet(f"font-size: {size}pt; font-weight: {600 if bold else 400}; color: {color};")


def style_primary(button: QPushButton) -> None:
    """The one main action of a screen."""
    hover = accent() if high_contrast() else ACCENT_HOVER
    button.setStyleSheet(
        f"QPushButton {{ background: {accent()}; color: {on_accent()}; border: 2px solid {accent()}; "
        f"border-radius: 6px; padding: 8px 22px; font-size: {HEADING_PT - 1}pt; font-weight: 600; }}"
        f"QPushButton:hover {{ background: {hover}; border-color: {hover}; }}"
        "QPushButton:focus { border-color: palette(window-text); }"
        "QPushButton:disabled { background: palette(mid); border-color: palette(mid); color: palette(window); }")


def style_secondary(button: QPushButton) -> None:
    line = hairline(QApplication.palette()).name()
    button.setStyleSheet(
        f"QPushButton {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 7px 14px; font-size: {BODY_PT}pt; }}"
        f"QPushButton:hover {{ border-color: {accent()}; }}"
        f"QPushButton:focus {{ border: 2px solid {accent()}; padding: 6px 13px; }}"
        f"QPushButton:disabled {{ color: {line}; }}")


def style_link(button: QPushButton) -> None:
    button.setFlat(True)
    button.setStyleSheet(
        f"QPushButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; "
        f"padding: 7px 8px; color: palette(link); font-size: {BODY_PT}pt; }}"
        "QPushButton:hover { text-decoration: underline; }"
        f"QPushButton:focus {{ border-color: {accent()}; }}"
        f"QPushButton:disabled {{ color: {hairline(QApplication.palette()).name()}; }}")


def style_small_link(button: QPushButton) -> None:
    """An action of one card among many: there when it is looked for."""
    button.setStyleSheet(
        f"QPushButton {{ background: transparent; border: none; padding: 4px 5px; color: palette(link); font-size: {SMALL_PT}pt; }}"
        "QPushButton:hover { text-decoration: underline; }")


def style_mark(label: QLabel) -> None:
    label.setStyleSheet(f"background: {MARK_COLOR}; color: {ON_MARK}; border-radius: 4px; padding: 2px 7px; "
                        f"font-size: {SMALL_PT}pt; font-weight: 600;")


def style_choice(button: QPushButton) -> None:
    """One of several side-by-side choices; the chosen one is filled."""
    line = hairline(QApplication.palette()).name()
    button.setCheckable(True)
    button.setStyleSheet(
        f"QPushButton {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 7px 14px; font-size: {BODY_PT}pt; }}"
        f"QPushButton:hover {{ border-color: {accent()}; }}"
        f"QPushButton:checked {{ background: {accent()}; border-color: {accent()}; color: {on_accent()}; }}"
        "QPushButton:focus { border: 2px solid palette(window-text); padding: 6px 13px; }")


def style_verdict(button: QPushButton, verdict: Verdict) -> None:
    button.setStyleSheet(f"background-color: {VERDICT_COLOR[verdict]}; color: white; padding: 4px 10px; border-radius: 3px; "
                         f"font-size: {SMALL_PT}pt;")


def style_check(box: QCheckBox) -> None:
    """A tick box whose empty box can be seen, too: the usual one all but vanishes on dark."""
    tick = asset(f"tick_{'light' if QColor(on_accent()).lightness() > 128 else 'dark'}.png").replace("\\", "/")
    edge = muted(QApplication.palette()).name()
    box.setStyleSheet(
        "QCheckBox { spacing: 7px; }"
        f"QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {edge}; border-radius: 3px; "
        "background: palette(base); }"
        f"QCheckBox::indicator:checked {{ background: {accent()}; border-color: {accent()}; image: url({tick}); }}"
        f"QCheckBox::indicator:focus, QCheckBox::indicator:hover {{ border: 2px solid palette(text); width: 12px; height: 12px; }}"
        f"QCheckBox::indicator:disabled {{ border-color: {hairline(QApplication.palette()).name()}; }}"
        "QCheckBox:focus { text-decoration: underline; }")


def style_radio(button: QRadioButton) -> None:
    edge = muted(QApplication.palette()).name()
    button.setStyleSheet(
        "QRadioButton { spacing: 7px; }"
        f"QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {edge}; border-radius: 8px; "
        "background: palette(base); }"
        f"QRadioButton::indicator:checked {{ width: 6px; height: 6px; border: 5px solid {accent()}; "
        f"background: {on_accent()}; }}"
        f"QRadioButton::indicator:focus {{ border-color: {accent()}; }}"
        "QRadioButton:focus { text-decoration: underline; }")


def style_field(field: QWidget) -> None:
    line = hairline(QApplication.palette()).name()
    field.setStyleSheet(
        f"QLineEdit {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 8px 10px; font-size: {BODY_PT}pt; }}"
        f"QLineEdit:focus {{ border: 2px solid {accent()}; padding: 7px 9px; }}")


def style_tab(button: QPushButton) -> None:
    """One of several lists to look at; the open one is underlined."""
    button.setCheckable(True)
    button.setStyleSheet(
        f"QPushButton {{ background: transparent; color: {muted(QApplication.palette()).name()}; border: none; "
        f"border-bottom: 3px solid transparent; padding: 6px 4px; margin-right: 14px; font-size: {HEADING_PT}pt; }}"
        f"QPushButton:hover {{ color: palette(window-text); }}"
        f"QPushButton:checked {{ color: palette(window-text); border-bottom-color: {accent()}; }}"
        "QPushButton:focus { background: palette(midlight); }")


def style_progress(bar: QProgressBar) -> None:
    bar.setFixedHeight(10)
    bar.setStyleSheet(
        f"QProgressBar {{ background: {hairline(QApplication.palette()).name()}; border: none; border-radius: 5px; }}"
        f"QProgressBar::chunk {{ background: {accent()}; border-radius: 5px; }}")


class ThemedWidget(QWidget):
    """A screen whose texts and buttons follow the Windows theme, also when it changes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stylers: dict[QWidget, Callable] = {}
        self._text_zoom = 1.0

    def styled(self, widget, style: Callable):
        self._stylers[widget] = style
        return widget

    def label(self, size: int = BODY_PT, bold: bool = False, soft: bool = False, text: str = "") -> QLabel:
        return self.styled(QLabel(text), lambda w: style_text(w, size, bold, soft))

    def button(self, text: str, style: Callable, tip: str = "") -> QPushButton:
        button = self.styled(QPushButton(text), style)
        button.setCursor(Qt.PointingHandCursor)
        button.setToolTip(tip)
        return button

    def apply_styles(self) -> None:
        for widget in self._stylers:
            self.apply_style(widget)

    def apply_style(self, widget: QWidget) -> None:
        self._stylers[widget](widget)
        zoom_style(widget, self._text_zoom)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ApplicationPaletteChange:
            self.apply_styles()
