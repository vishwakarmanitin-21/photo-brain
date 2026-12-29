"""A scrolling area of equal tiles that only builds the ones near the screen.

A photo card is a dozen widgets, so building one for every photo of a large
folder takes seconds. Here a folder of any size costs as much as one screenful.
"""
from typing import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QWidget

_GAP = 8
_SPARE_ROWS = 1     # built above and below the screen, so a small scroll shows no gap


class TileArea(QAbstractScrollArea):
    scrolled = Signal()     # other tiles may be on screen now

    def __init__(self, make_tile: Callable[[str], QWidget], parent=None):
        super().__init__(parent)
        self.tiles: dict[str, QWidget] = {}     # only those that are built right now
        self.columns = 1
        self._make_tile = make_tile
        self._keys: list[str] = []
        self._index: dict[str, int] = {}
        self._tile = QSize(100, 100)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setBackgroundRole(QPalette.Window)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.verticalScrollBar().setSingleStep(40)

    def show_tiles(self, keys: list[str], tile: QSize) -> None:
        """Show these tiles, all of size `tile`, from the top."""
        self._drop(list(self.tiles))
        self._keys = keys
        self._index = {key: i for i, key in enumerate(keys)}
        self._tile = tile
        self._arrange(None)

    def resize_tiles(self, tile: QSize) -> None:
        """The owner made the tiles bigger or smaller; lay them out again."""
        place = self._place()
        self._tile = tile
        self._arrange(place)

    def index_of(self, key: str | None) -> int:
        return self._index.get(key, -1)

    def on_screen(self) -> list[str]:
        """The tiles the user can see, at least in part, from the top down."""
        return self._keys_in_rows(*self._visible_rows())

    def ensure_visible(self, key: str | None) -> None:
        if key not in self._index:
            return
        top = _GAP + self._index[key] // self.columns * self._row_height()
        bar = self.verticalScrollBar()
        if top - _GAP < bar.value() or self._tile.height() > self.viewport().height():
            bar.setValue(top - _GAP)
        elif top + self._tile.height() + _GAP > bar.value() + self.viewport().height():
            bar.setValue(top + self._tile.height() + _GAP - self.viewport().height())

    # ── Laying out ───────────────────────────────────────

    def _row_height(self) -> int:
        return self._tile.height() + _GAP

    def _visible_rows(self) -> tuple[int, int]:
        top = self.verticalScrollBar().value()
        return top // self._row_height(), (top + max(1, self.viewport().height()) - 1) // self._row_height()

    def _keys_in_rows(self, first: int, last: int) -> list[str]:
        return self._keys[max(0, first) * self.columns:(last + 1) * self.columns]

    def _place(self) -> tuple[str, int] | None:
        """The first tile on screen and how far it is scrolled past the top."""
        seen = self.on_screen()
        return (seen[0], self.verticalScrollBar().value() % self._row_height()) if seen else None

    def _arrange(self, place: tuple[str, int] | None) -> None:
        height = self.viewport().height()
        self.columns = max(1, (self.viewport().width() - _GAP) // (self._tile.width() + _GAP))
        rows = -(-len(self._keys) // self.columns)
        bar = self.verticalScrollBar()
        bar.setPageStep(height)
        bar.setRange(0, max(0, _GAP + rows * self._row_height() - height))
        key, past = place or (None, 0)
        row = self._index.get(key, 0) // self.columns
        bar.setValue(row * self._row_height() + min(past, self._tile.height()))
        self._draw()

    def _draw(self) -> None:
        first, last = self._visible_rows()
        wanted = self._keys_in_rows(first - _SPARE_ROWS, last + _SPARE_ROWS)
        keep = set(wanted)
        self._drop([key for key in self.tiles if key not in keep])
        top = _GAP - self.verticalScrollBar().value()
        for key in wanted:
            tile = self.tiles.get(key)
            new = tile is None
            if new:
                tile = self.tiles[key] = self._make_tile(key)
                tile.setParent(self.viewport())
            row, column = divmod(self._index[key], self.columns)
            tile.move(_GAP + column * (self._tile.width() + _GAP), top + row * self._row_height())
            if new:
                tile.show()

    def _drop(self, keys: list[str]) -> None:
        for key in keys:
            tile = self.tiles.pop(key)
            tile.setParent(None)    # gone at once; deleted when Qt is done with it
            tile.deleteLater()

    def resizeEvent(self, event) -> None:
        self._arrange(self._place())
        self.scrolled.emit()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().scroll(0, dy)
        self._draw()
        self.scrolled.emit()
