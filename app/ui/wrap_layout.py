"""A row of controls that wraps onto more lines when the window gets narrow."""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLabel, QLayout, QWidget

_LABEL_GAP = 4


class WrapLayout(QLayout):
    """Left to right, then the next line. A label ending in ":" stays with the
    control after it, so "Sort:" is never left alone at the end of a line."""

    def __init__(self, spacing: int = 8, parent=None):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for group in self._groups():
            size = size.expandedTo(self._group_size(group))
        return size

    def _groups(self) -> list[list]:
        """Visible items, with each "Label:" joined to what follows it."""
        groups, open_group = [], []
        for item in self._items:
            if item.isEmpty():
                continue
            open_group.append(item)
            widget: QWidget = item.widget()
            if not (isinstance(widget, QLabel) and widget.text().endswith(":")):
                groups.append(open_group)
                open_group = []
        return groups + ([open_group] if open_group else [])

    def _group_size(self, group: list) -> QSize:
        hints = [item.sizeHint().expandedTo(item.minimumSize()) for item in group]
        return QSize(sum(h.width() for h in hints) + _LABEL_GAP * (len(group) - 1), max(h.height() for h in hints))

    def _place(self, rect: QRect, move: bool) -> int:
        """Lay the lines out in `rect` and return the height they need."""
        y = rect.y()
        for line in self._lines(rect.width()):
            height = max(self._group_size(group).height() for group in line)
            if move:
                x = rect.x()
                for group in line:
                    for item in group:
                        hint = item.sizeHint().expandedTo(item.minimumSize())
                        item.setGeometry(QRect(QPoint(x, y + (height - hint.height()) // 2), hint))
                        x += hint.width() + _LABEL_GAP
                    x += self.spacing() - _LABEL_GAP
            y += height + self.spacing()
        return max(0, y - self.spacing() - rect.y())

    def _lines(self, width: int) -> list[list]:
        lines, used = [], 0
        for group in self._groups():
            needed = self._group_size(group).width()
            if lines and used + self.spacing() + needed <= width:
                lines[-1].append(group)
                used += self.spacing() + needed
            else:
                lines.append([group])
                used = needed
        return lines
