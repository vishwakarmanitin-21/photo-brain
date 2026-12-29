"""One look for PhotoBrain's screens: colours, text sizes and buttons.

Everything is derived from the system palette, so light, dark and high-contrast
Windows themes all work. The verdict colours carry white text at 4.5:1 or better.
"""
from typing import Callable

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QPushButton, QWidget

from app.core.models import Verdict

ACCENT = "#1F6FEB"
ACCENT_HOVER = "#1A5FCC"

VERDICT_COLOR = {
    Verdict.KEEP: "#2E7D32",
    Verdict.ARCHIVE: "#A84B00",
    Verdict.DELETE: "#C62828",
    Verdict.REVIEW: "#5F6368",
}
VERDICT_LABEL = {
    Verdict.KEEP: "Keep",
    Verdict.ARCHIVE: "Set aside",
    Verdict.DELETE: "Recycle Bin",
    Verdict.REVIEW: "Not decided",
}

TITLE_PT, HEADING_PT, BODY_PT, SMALL_PT = 20, 12, 10, 9


def muted(palette: QPalette) -> QColor:
    """Secondary text: softer than the main text, still at least 4.5:1."""
    text, back = palette.color(QPalette.WindowText), palette.color(QPalette.Window)
    share = 0.70
    return QColor(*(round(t * share + b * (1 - share)) for t, b in (
        (text.red(), back.red()), (text.green(), back.green()), (text.blue(), back.blue()))))


def hairline(palette: QPalette) -> QColor:
    """Colour of thin borders around cards and buttons."""
    text, back = palette.color(QPalette.WindowText), palette.color(QPalette.Window)
    share = 0.20
    return QColor(*(round(t * share + b * (1 - share)) for t, b in (
        (text.red(), back.red()), (text.green(), back.green()), (text.blue(), back.blue()))))


def style_text(label: QLabel, size: int = BODY_PT, bold: bool = False, soft: bool = False) -> None:
    color = muted(QApplication.palette()).name() if soft else "palette(window-text)"
    label.setStyleSheet(f"font-size: {size}pt; font-weight: {600 if bold else 400}; color: {color};")


def style_primary(button: QPushButton) -> None:
    """The one main action of a screen."""
    button.setStyleSheet(
        f"QPushButton {{ background: {ACCENT}; color: white; border: 2px solid {ACCENT}; "
        f"border-radius: 6px; padding: 8px 22px; font-size: {HEADING_PT - 1}pt; font-weight: 600; }}"
        f"QPushButton:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}"
        "QPushButton:focus { border-color: palette(window-text); }"
        "QPushButton:disabled { background: palette(mid); border-color: palette(mid); color: palette(window); }")


def style_secondary(button: QPushButton) -> None:
    line = hairline(QApplication.palette()).name()
    button.setStyleSheet(
        f"QPushButton {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 7px 14px; font-size: {BODY_PT}pt; }}"
        f"QPushButton:hover {{ border-color: {ACCENT}; }}"
        f"QPushButton:focus {{ border: 2px solid {ACCENT}; padding: 6px 13px; }}"
        f"QPushButton:disabled {{ color: {line}; }}")


def style_link(button: QPushButton) -> None:
    button.setFlat(True)
    button.setStyleSheet(
        f"QPushButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; "
        f"padding: 7px 8px; color: palette(link); font-size: {BODY_PT}pt; }}"
        "QPushButton:hover { text-decoration: underline; }"
        f"QPushButton:focus {{ border-color: {ACCENT}; }}"
        f"QPushButton:disabled {{ color: {hairline(QApplication.palette()).name()}; }}")


def style_choice(button: QPushButton) -> None:
    """One of several side-by-side choices; the chosen one is filled."""
    line = hairline(QApplication.palette()).name()
    button.setCheckable(True)
    button.setStyleSheet(
        f"QPushButton {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 7px 14px; font-size: {BODY_PT}pt; }}"
        f"QPushButton:hover {{ border-color: {ACCENT}; }}"
        f"QPushButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}"
        "QPushButton:focus { border: 2px solid palette(window-text); padding: 6px 13px; }")


def style_field(field: QWidget) -> None:
    line = hairline(QApplication.palette()).name()
    field.setStyleSheet(
        f"QLineEdit {{ background: palette(base); color: palette(text); border: 1px solid {line}; "
        f"border-radius: 6px; padding: 8px 10px; font-size: {BODY_PT}pt; }}"
        f"QLineEdit:focus {{ border: 2px solid {ACCENT}; padding: 7px 9px; }}")


def style_tab(button: QPushButton) -> None:
    """One of several lists to look at; the open one is underlined."""
    button.setCheckable(True)
    button.setStyleSheet(
        f"QPushButton {{ background: transparent; color: {muted(QApplication.palette()).name()}; border: none; "
        f"border-bottom: 3px solid transparent; padding: 6px 4px; margin-right: 14px; font-size: {HEADING_PT}pt; }}"
        f"QPushButton:hover {{ color: palette(window-text); }}"
        f"QPushButton:checked {{ color: palette(window-text); border-bottom-color: {ACCENT}; }}"
        "QPushButton:focus { background: palette(midlight); }")


def style_progress(bar: QProgressBar) -> None:
    bar.setFixedHeight(10)
    bar.setStyleSheet(
        f"QProgressBar {{ background: {hairline(QApplication.palette()).name()}; border: none; border-radius: 5px; }}"
        f"QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}")


class ThemedWidget(QWidget):
    """A screen whose texts and buttons follow the Windows theme, also when it changes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stylers: dict[QWidget, Callable] = {}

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
        for widget, style in self._stylers.items():
            style(widget)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ApplicationPaletteChange:
            self.apply_styles()
