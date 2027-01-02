"""Virtual media list. Extract thumbnails only for visible local files."""

import subprocess
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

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
from .model import Media

COLORS = {
    "Completed": "#50dfad",
    "Skipped": "#f2bc68",
    "Downloading": "#7aafff",
    "Failed": "#ff8495",
    "Retry": "#ffc077",
}


FINAL_STATES = ("Completed", "Skipped", "Failed")
ACTIVE_STATES = ("Downloading", "Retry")
SAVED_STATES = ("Completed", "Skipped")


class MediaRow(NamedTuple):
    item: Media
    state: str = "Pending"
    detail: Path | str | None = None
    progress: str = ""


class MediaModel(QAbstractTableModel):
    """Own both the rows and their counts so retries cannot inflate the totals."""

    def __init__(self):
        super().__init__()
        self.rows: list[MediaRow] = []
        self.counts = Counter()
        self.active = set()
        self.positions = {}
        self.cache = OrderedDict()

    def clear(self):
        self.beginResetModel()
        self.rows.clear()
        self.counts.clear()
        self.active.clear()
        self.positions.clear()
        self.cache.clear()
        self.endResetModel()

    def add(self, items):
        items = list(
            dict.fromkeys(item for item in items if item not in self.positions)
        )
        if not items:
            return
        self.beginInsertRows(
            self.index(-1, -1), len(self.rows), len(self.rows) + len(items) - 1
        )
        for item in items:
            self.positions[item] = len(self.rows)
            self.rows.append(MediaRow(item))
        self.counts["Pending"] += len(items)
        self.endInsertRows()

    def update(self, item, status, detail=None, progress=""):
        i = self.positions.get(item)
        if i is None:
            return
        previous = self.rows[i]
        row = MediaRow(item, status, detail, progress)
        if row == previous:
            return
        self.rows[i] = row
        if previous.state == status and previous.detail == detail:
            self.dataChanged.emit(self.index(i, 2), self.index(i, 2))
            return
        if previous.state != status:
            self.counts[previous.state] -= 1
            self.counts[status] += 1
            if status in ACTIVE_STATES:
                self.active.add(item)
            else:
                self.active.discard(item)
        self.dataChanged.emit(self.index(i, 0), self.index(i, 3))

    def stop_active(self):
        for item in tuple(self.active):
            self.update(item, "Stopped")

    def mark_scanned(self):
        pending = self.counts["Pending"]
        if not pending:
            return
        for index, row in enumerate(self.rows):
            if row.state == "Pending":
                self.rows[index] = row._replace(state="Scanned")
        self.counts["Pending"] = 0
        self.counts["Scanned"] += pending
        self.dataChanged.emit(self.index(0, 3), self.index(len(self.rows) - 1, 3))

    @property
    def processed(self):
        return sum(self.counts[state] for state in FINAL_STATES)

    def rowCount(self, parent):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent):
        return 4

    def headerData(self, col, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ("Media", "Quality", "Progress", "Status")[col]

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        item, state, detail, pct = self.rows[index.row()]
        path = detail if state in SAVED_STATES else None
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
            if not index.isValid():
                continue
            _item, state, path, _ = self.items.rows[index.row()]
            if state not in SAVED_STATES or path in self.items.cache:
                continue
            self.current = path
            self.items.cache[path] = None
            if len(self.items.cache) > 160:
                self.items.cache.popitem(last=False)
            self.future = self.pool.submit(thumbnail, path)
            break
