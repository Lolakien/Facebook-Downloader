"""Virtual media list. Extract thumbnails only for visible local files."""

import subprocess
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import (
    QAbstractTableModel,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from .history import quality_of

COLORS = {
    "Completed": "#50dfad",
    "Skipped": "#f2bc68",
    "Downloading": "#7aafff",
    "Failed": "#ff8495",
    "Retry": "#ffc077",
}


class MediaModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.positions = {}
        self.cache = OrderedDict()

    def clear(self):
        self.beginResetModel()
        self.rows.clear()
        self.positions.clear()
        self.cache.clear()
        self.endResetModel()

    def add(self, items):
        if not items:
            return
        self.beginInsertRows(
            self.index(-1, -1), len(self.rows), len(self.rows) + len(items) - 1
        )
        for item in items:
            self.positions[item] = len(self.rows)
            self.rows.append([item, "Pending", None, ""])
        self.endInsertRows()

    def update(self, item, status, detail=None, progress=""):
        i = self.positions.get(item)
        if i is None:
            return
        self.rows[i] = [item, status, detail, progress]
        self.dataChanged.emit(self.index(i, 0), self.index(i, 3))

    def rowCount(self, parent):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent):
        return 4

    def headerData(self, col, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ("Media", "Quality", "Progress", "Status")[col]

    def data(self, index, role):
        item, state, detail, pct = self.rows[index.row()]
        path = detail if state in ("Completed", "Skipped") else None
        col = index.column()
        if role == Qt.DisplayRole:
            if col == 0:
                return path.name if path else f"{item.kind.capitalize()}  ·  {item.id}"
            if col == 1:
                return (quality_of(path, item) if path else None) or "—"
            if col == 2:
                return "100%" if path else pct or "—"
            return state
        if role == Qt.ToolTipRole:
            return str(detail or item.id)
        if role == Qt.DecorationRole and col == 0 and path:
            return self.cache.get(path)
        if role == Qt.ForegroundRole and col == 3:
            return QColor(COLORS.get(state, "#abb8d0"))


def thumbnail(path):
    try:
        return subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                "scale=58:44:force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


class MediaView(QTableView):
    def __init__(self):
        super().__init__()
        self.items = MediaModel()
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.items)
        self.proxy.setFilterKeyColumn(3)
        self.setModel(self.proxy)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(54)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for col in range(1, 4):
            self.setColumnWidth(col, 140)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setIconSize(QSize(58, 44))
        self.setShowGrid(False)
        self.setStyleSheet(
            "QTableView{background:transparent;border:0;selection-background-color:#304976}"
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.preview)
        self.timer.start(180)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="thumbnail")
        self.future = None

    def shutdown(self):
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def preview(self):
        if self.future is not None:
            if not self.future.done():
                return
            future, self.future = self.future, None
            path = self.current
            if path in self.items.cache:
                pix = QPixmap()
                if pix.loadFromData(future.result()):
                    self.items.cache[path] = pix
                    self.viewport().update()
        if not self.isVisible():
            return
        start = self.rowAt(0)
        if start < 0:
            return
        for i in range(
            start, min(self.proxy.rowCount(), start + self.height() // 54 + 2)
        ):
            index = self.proxy.mapToSource(self.proxy.index(i, 0))
            _item, state, path, _ = self.items.rows[index.row()]
            if state not in ("Completed", "Skipped") or path in self.items.cache:
                continue
            self.current = path
            self.items.cache[path] = None
            if len(self.items.cache) > 160:
                self.items.cache.popitem(last=False)
            self.future = self.pool.submit(thumbnail, path)
            break
