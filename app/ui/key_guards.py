"""Who gets a key press or a wheel turn in the detailed review: the grid, or the control in focus."""
from PySide6.QtCore import QEvent, QObject, Qt


class _CtrlWheelZoom(QObject):
    """Ctrl + mouse wheel over the grid changes the tile size (FEAT-07);
    a plain wheel still scrolls."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            steps = event.angleDelta().y() / 120
            if steps:
                self._callback(steps)
            return True
        return False


class _KeyPassthroughGuard(QObject):
    """Stops the view-wide single-key shortcuts from stealing keys that the
    focused control needs for its own navigation.

    Qt asks the focused widget — via a ShortcutOverride event — whether it
    wants a key before firing a matching shortcut. QLineEdit already claims
    printable keys (so the search box was fine), but QComboBox and
    QListWidget do not. That let the review's arrow shortcuts swallow group-
    list navigation and, worse, let "D" fire a DELETE while the user was
    merely changing a dropdown. Accepting the override here delivers the key
    to the control instead of the shortcut.

    Modifier combos (Ctrl+Z, Ctrl+Enter, Ctrl+arrows) are never claimed, so
    they keep working from anywhere.
    """

    def __init__(self, keys=(), claim_text_keys: bool = False, parent=None):
        super().__init__(parent)
        self._keys = set(keys)
        self._claim_text_keys = claim_text_keys

    def eventFilter(self, obj, event):
        if event.type() == QEvent.ShortcutOverride:
            if event.modifiers() & (
                Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier
            ):
                return False  # global combos stay global
            if event.key() in self._keys:
                event.accept()
                return True
            if self._claim_text_keys and event.text().isalnum():
                event.accept()  # type-to-search, never a verdict
                return True
        return False


# Keys a list/combo needs for its own navigation.
_NAV_KEYS = (
    Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End,
    Qt.Key_PageUp, Qt.Key_PageDown,
)
# Space/Enter open the full-size viewer from the grid; a focused dropdown or
# the search box needs them for itself (open the list, confirm the search).
_ACTIVATE_KEYS = (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter)
