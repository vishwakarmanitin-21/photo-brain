"""A grid of photos that stays fast with many thousands of them.

Only the tiles on screen are drawn and only their pictures are loaded, off the UI
thread and newest request first, so scrolling never waits for the disk. The grid
shows and reports; whoever owns it decides what a click means.
"""
from collections import OrderedDict
from typing import Callable, Optional

from PySide6.QtCore import (
    QAbstractListModel, QEvent, QModelIndex, QObject, QPoint, QRect, QRectF, QRunnable, QSize, Qt,
    QThreadPool, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

from app.core.models import Photo, Verdict
from app.core.video import length_text
from app.ui.close_loader import CloseLoader
from app.ui.taken import day_text, taken_text
from app.ui.theme import BODY_PT, MARK_COLOR, ON_MARK, SMALL_PT, VERDICT_COLOR, VERDICT_LABEL, accent, hairline, muted

PhotoRole = Qt.UserRole + 1

_TILE_MIN = 210         # narrowest tile; tiles widen so each row fills the window
_GAP = 6                # around each card
_PAD = 8                # inside each card
_IMAGE_SHAPE = 0.75     # height of the picture area per width
_PICTURES_KEPT = 500    # ready-to-draw pictures (about 200 MB at the very most)
_LOADERS = 4
_SMALL_PX = 370         # up to here the saved small picture (320 pixels) looks sharp enough
_STEP_PX = 160          # sharp pictures come in steps of this, so that not every new size reloads them


class _Loaded(QObject):
    done = Signal(str, QImage)


class _Load(QRunnable):
    def __init__(self, photo_id: str, path: str, relay: _Loaded):
        super().__init__()
        self.photo_id, self.path, self.relay = photo_id, path, relay

    def run(self):
        image = QImage(self.path)
        try:
            self.relay.done.emit(self.photo_id, image)
        except RuntimeError:
            pass    # the grid is gone


class ThumbLoader(QObject):
    """Keeps the pictures of recently shown tiles; loads the others on demand."""

    ready = Signal(str)     # photo id

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pictures: OrderedDict[str, QPixmap] = OrderedDict()
        self._waiting: set[str] = set()
        self._order = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_LOADERS)
        self._relay = _Loaded()
        self._relay.done.connect(self._on_done)

    def get(self, photo: Photo) -> Optional[QPixmap]:
        """The picture if it is ready (null if it can't be shown); else None and load it."""
        picture = self._pictures.get(photo.id)
        if picture is not None:
            self._pictures.move_to_end(photo.id)
            return picture
        if photo.thumb_path and photo.id not in self._waiting:
            self._waiting.add(photo.id)
            self._order += 1    # what was asked for last is on screen now
            self._pool.start(_Load(photo.id, photo.thumb_path, self._relay), self._order)
        return None

    def forget(self, photo_id: str) -> None:
        self._pictures.pop(photo_id, None)

    def clear(self) -> None:
        self._pool.clear()
        self._waiting.clear()
        self._pictures.clear()

    def wait(self) -> None:
        self._pool.waitForDone(5000)

    def _on_done(self, photo_id: str, image: QImage) -> None:
        self._waiting.discard(photo_id)
        self._pictures[photo_id] = QPixmap.fromImage(image)
        while len(self._pictures) > _PICTURES_KEPT:
            self._pictures.popitem(last=False)
        self.ready.emit(photo_id)


class PhotoListModel(QAbstractListModel):
    def __init__(self, reason_of: Callable[[Photo], str], is_unsure: Callable[[Photo], bool], parent=None):
        super().__init__(parent)
        self._photos: list[Photo] = []
        self._row_of: dict[str, int] = {}
        self._reason_of = reason_of
        self.is_unsure = is_unsure

    def set_photos(self, photos: list[Photo]) -> None:
        self.beginResetModel()
        self._photos = photos
        self._row_of = {p.id: row for row, p in enumerate(photos)}
        self.endResetModel()

    def photos(self) -> list[Photo]:
        return self._photos

    def reason(self, photo: Photo) -> str:
        return self._reason_of(photo)

    def index_of(self, photo_id: str) -> QModelIndex:
        row = self._row_of.get(photo_id)
        return self.index(row) if row is not None else QModelIndex()

    def refresh(self, photo_id: str) -> None:
        index = self.index_of(photo_id)
        if index.isValid():
            self.dataChanged.emit(index, index)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._photos)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        photo = self._photos[index.row()]
        if role == PhotoRole:
            return photo
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            kind = f"video of {length_text(photo.duration)}, " if photo.is_video else ""
            return f"{photo.filename}, {kind}{VERDICT_LABEL[photo.verdict]}, {self._reason_of(photo)}{', please check' if self.is_unsure(photo) else ''}"
        if role == Qt.ToolTipRole:
            return "\n".join(text for text in (photo.filename, taken_text(photo), self._reason_of(photo)) if text)
        return None


class PhotoTileDelegate(QStyledItemDelegate):
    """Draws a card: the whole picture, a keep/set-aside button, when, and why."""

    toggled = Signal(str)       # photo id: its button was clicked

    def __init__(self, loader: ThumbLoader, close: CloseLoader, parent=None):
        super().__init__(parent)
        self._loader, self._close = loader, close
        self.sharp_px = 0       # how large pictures are loaded from the photos; 0: the small ones do
        self.set_zoom(1.0)
        self.tile_size = QSize(_TILE_MIN, self.tile_height(_TILE_MIN))     # set by the grid

    def set_zoom(self, zoom: float) -> None:
        self._button_font = QFont()
        self._button_font.setPointSizeF(SMALL_PT * zoom)
        self._button_font.setBold(True)
        self._small_font = QFont()
        self._small_font.setPointSizeF(SMALL_PT * zoom)
        self._body_font = QFont()
        self._body_font.setPointSizeF(BODY_PT * zoom)
        self._button_metrics = QFontMetrics(self._button_font)
        self._small_metrics = QFontMetrics(self._small_font)
        self._body_metrics = QFontMetrics(self._body_font)
        self._button_height = self._button_metrics.height() + round(10 * zoom)

    @staticmethod
    def picture_width(tile_width: int) -> int:
        return tile_width - 2 * (_GAP + _PAD)

    def tile_height(self, width: int) -> int:
        picture = round(self.picture_width(width) * _IMAGE_SHAPE)
        return 2 * (_GAP + _PAD) + picture + 8 + self._button_height + 6 + self._body_metrics.height()

    def _parts(self, tile: QRect, verdict: Verdict) -> tuple[QRect, QRect, QRect, QRect]:
        """Card, picture, button and reason areas of a tile."""
        card = tile.adjusted(_GAP, _GAP, -_GAP, -_GAP)
        inner = card.adjusted(_PAD, _PAD, -_PAD, -_PAD)
        picture = QRect(inner.left(), inner.top(), inner.width(), round(inner.width() * _IMAGE_SHAPE))
        width = self._button_metrics.horizontalAdvance(VERDICT_LABEL[verdict]) + 22
        button = QRect(inner.left(), picture.bottom() + 9, width, self._button_height)
        reason = QRect(inner.left(), button.bottom() + 7, inner.width(), self._body_metrics.height())
        return card, picture, button, reason

    def paint(self, painter: QPainter, option, index) -> None:
        photo = index.data(PhotoRole)
        card, picture_area, button, reason_area = self._parts(option.rect, photo.verdict)
        palette = option.palette
        selected = bool(option.state & QStyle.State_Selected)
        soft = muted(palette)

        painter.save()
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.setPen(QPen(QColor(accent()), 3) if selected else QPen(hairline(palette), 1))
        painter.setBrush(palette.color(QPalette.Base))
        painter.drawRoundedRect(QRectF(card).adjusted(1, 1, -1, -1), 8, 8)

        target = picture_area
        picture = self._loader.get(photo)
        if self.sharp_px:
            close = self._close.get(photo)
            if close is not None:
                picture = close.picture
            else:
                self._close.ask(photo, [], QSize(self.sharp_px, self.sharp_px), 0)
        if picture is not None and not picture.isNull():
            size = picture.size().scaled(picture_area.size(), Qt.KeepAspectRatio)
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(picture_area.center())
            painter.drawPixmap(target, picture)
        else:
            unreadable = picture is not None or (photo.sharpness <= 0 and photo.brightness <= 0)
            painter.setPen(soft)
            painter.setFont(self._small_font)
            painter.drawText(picture_area, Qt.AlignCenter, "Can't be shown" if unreadable else "Loading…")

        if photo.is_video:
            self._paint_length(painter, target, photo)
        if index.model().is_unsure(photo):
            self._paint_mark(painter, picture_area)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(VERDICT_COLOR[photo.verdict]))
        painter.drawRoundedRect(button, 6, 6)
        painter.setPen(Qt.white)
        painter.setFont(self._button_font)
        painter.drawText(button, Qt.AlignCenter, VERDICT_LABEL[photo.verdict])

        painter.setPen(soft)
        painter.setFont(self._small_font)
        when = QRect(button.right() + 8, button.top(), reason_area.right() - button.right() - 8, button.height())
        painter.drawText(when, Qt.AlignRight | Qt.AlignVCenter, self.when_text(photo, when.width()))

        painter.setPen(palette.color(QPalette.Text))
        painter.setFont(self._body_font)
        painter.drawText(reason_area, Qt.AlignLeft | Qt.AlignVCenter, self._body_metrics.elidedText(
            index.model().reason(photo), Qt.ElideRight, reason_area.width()))
        painter.restore()

    def when_text(self, photo: Photo, room: int) -> str:
        """Day, year and time; without the time where they don't all fit."""
        for text in (taken_text(photo), day_text(photo)):
            if self._small_metrics.horizontalAdvance(text) <= room:
                return text
        return self._small_metrics.elidedText(text, Qt.ElideRight, room)

    def _paint_mark(self, painter: QPainter, picture: QRect) -> None:
        text = "Please check"
        size = QSize(self._button_metrics.horizontalAdvance(text) + 14, self._button_metrics.height() + 6)
        badge = QRect(picture.topLeft(), size)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(MARK_COLOR))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor(ON_MARK))
        painter.setFont(self._button_font)
        painter.drawText(badge, Qt.AlignCenter, text)

    def _paint_length(self, painter: QPainter, picture: QRect, photo: Photo) -> None:
        """A play sign and how long the video is, over the corner of its picture."""
        text = f"▶ {length_text(photo.duration)}"
        size = QSize(self._button_metrics.horizontalAdvance(text) + 16, self._button_metrics.height() + 6)
        badge = QRect(picture.right() - size.width() - 5, picture.bottom() - size.height() - 5,
                      size.width(), size.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 175))
        painter.drawRoundedRect(badge, 5, 5)
        painter.setPen(Qt.white)
        painter.setFont(self._button_font)
        painter.drawText(badge, Qt.AlignCenter, text)

    def sizeHint(self, option, index) -> QSize:
        return self.tile_size

    def on_button(self, tile: QRect, photo: Photo, pos) -> bool:
        return self._parts(tile, photo.verdict)[2].contains(pos)

    def editorEvent(self, event, model, option, index) -> bool:
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            photo = index.data(PhotoRole)
            if event.button() == Qt.LeftButton and self.on_button(option.rect, photo, event.position().toPoint()):
                if event.type() == QEvent.MouseButtonRelease:
                    self.toggled.emit(photo.id)
                return True
        return super().editorEvent(event, model, option, index)


class PhotoGrid(QListView):
    """The grid widget. Signals carry photo ids; the owner changes the photos."""

    toggle_requested = Signal(list)             # photo ids
    verdict_requested = Signal(list, object)    # photo ids, Verdict
    open_requested = Signal(str)
    selection_changed = Signal()

    _KEYS = {Qt.Key_K: Verdict.KEEP, Qt.Key_A: Verdict.ARCHIVE}

    def __init__(self, reason_of: Callable[[Photo], str], is_unsure: Callable[[Photo], bool] = lambda photo: False,
                 parent=None):
        super().__init__(parent)
        self._loader = ThumbLoader(self)
        self._close = CloseLoader(self)
        self._zoom = 1.0
        self._model = PhotoListModel(reason_of, is_unsure, self)
        self._tiles = PhotoTileDelegate(self._loader, self._close, self)
        self.setModel(self._model)
        self.setItemDelegate(self._tiles)
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QListView.NoFrame)
        self.setMouseTracking(True)
        self.setAccessibleName("Photos")
        self.viewport().setAutoFillBackground(False)
        self._loader.ready.connect(self._model.refresh)
        self._close.ready.connect(self._model.refresh)
        self._tiles.toggled.connect(lambda photo_id: self.toggle_requested.emit([photo_id]))
        self.doubleClicked.connect(self._on_double_click)

    # ── content ──
    def set_photos(self, photos: list[Photo]) -> None:
        self._model.set_photos(photos)
        self.scrollToTop()
        if photos:
            self.setCurrentIndex(self._model.index(0))
            self.clearSelection()
        self.selection_changed.emit()

    def photos(self) -> list[Photo]:
        return self._model.photos()

    def forget_pictures(self) -> None:
        self._loader.clear()
        self._close.clear()

    def wait_for_pictures(self) -> None:
        self._loader.wait()
        self._close.wait()

    def refresh(self, photo_id: str) -> None:
        self._model.refresh(photo_id)

    def picture_changed(self, photo_id: str) -> None:
        self._loader.forget(photo_id)
        self._model.refresh(photo_id)

    def selected_ids(self) -> list[str]:
        return [i.data(PhotoRole).id for i in sorted(self.selectedIndexes(), key=lambda i: i.row())]

    def select(self, photo_id: str) -> None:
        index = self._model.index_of(photo_id)
        if index.isValid():
            self.setCurrentIndex(index)
            self.scrollTo(index)

    # ── layout ──
    def set_zoom(self, zoom: float) -> None:
        """Tiles and texts in another size, with the same photo at the top."""
        top = self.indexAt(self.viewport().rect().topLeft() + QPoint(_GAP + _PAD, _GAP + _PAD))
        self._zoom = zoom
        self._tiles.set_zoom(zoom)
        self._close.set_zoom(zoom)
        self._fit_tiles()
        self.doItemsLayout()
        if top.isValid():
            self.scrollTo(top, QAbstractItemView.PositionAtTop)

    def paintEvent(self, event) -> None:
        if self._tiles.sharp_px:
            self._close.wanted = frozenset(p.id for p in self._on_screen())
        super().paintEvent(event)

    def _on_screen(self) -> list[Photo]:
        """The photos to be seen now, and a row more on either side."""
        tile = self.gridSize()
        across = max(1, self.viewport().width() // max(1, tile.width()))
        row = self.verticalScrollBar().value() // max(1, tile.height())
        rows = self.viewport().height() // max(1, tile.height()) + 3
        return self.photos()[max(0, row - 1) * across:(row + rows) * across]

    def resizeEvent(self, event) -> None:
        self._fit_tiles()
        super().resizeEvent(event)

    def _fit_tiles(self) -> None:
        room = self.viewport().width() - 2
        least = min(max(1, room), round(_TILE_MIN * self._zoom))
        width = max(least, room // max(1, room // least))
        size = QSize(width, self._tiles.tile_height(width))
        need = self._tiles.picture_width(width) * self.devicePixelRatioF()
        sharp = 0 if need <= _SMALL_PX else -(-round(need) // _STEP_PX) * _STEP_PX
        if sharp != self._tiles.sharp_px:
            self._tiles.sharp_px = sharp
            self._close.clear()
        if size != self.gridSize():
            self._tiles.tile_size = size
            self.setGridSize(size)
            self.verticalScrollBar().setSingleStep(max(20, size.height() // 6))

    # ── input ──
    def selectionChanged(self, selected, deselected) -> None:
        super().selectionChanged(selected, deselected)
        self.selection_changed.emit()

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        over = index.isValid() and self._tiles.on_button(self.visualRect(index), index.data(PhotoRole), pos)
        self.viewport().setCursor(Qt.PointingHandCursor if over else Qt.ArrowCursor)

    def _on_double_click(self, index) -> None:
        pos = self.viewport().mapFromGlobal(self.cursor().pos())
        photo = index.data(PhotoRole)
        if not self._tiles.on_button(self.visualRect(index), photo, pos):
            self.open_requested.emit(photo.id)

    def keyPressEvent(self, event) -> None:
        ids = self.selected_ids()
        plain = not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier)
        if ids and plain and event.key() in self._KEYS:
            self.verdict_requested.emit(ids, self._KEYS[event.key()])
        elif ids and plain and event.key() == Qt.Key_Space:
            self.toggle_requested.emit(ids)
        elif ids and plain and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.open_requested.emit(ids[0])
        else:
            super().keyPressEvent(event)
