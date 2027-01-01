"""Windows desktop client for one Facebook profile tab at a time."""

import sys
import time
from collections import Counter
from pathlib import Path
from queue import Empty

from PIL import Image
from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .gui_debug import Watchdog
from .gui_list import COLORS, MediaView
from .gui_style import (
    DEFAULTS,
    Appearance,
    background,
    read_image,
    stylesheet,
    wallpaper,
)
from .gui_worker import BOTH, RESUME, SCAN, Job, Worker, parse


def label(text, style="sub"):
    w = QLabel(text)
    w.setObjectName(style)
    w.setTextFormat(Qt.PlainText)
    return w


def row(layout):
    h = QHBoxLayout()
    h.setSpacing(10)
    layout.addLayout(h)
    return h


def button(layout, name, slot):
    b = QPushButton(name)
    b.clicked.connect(slot)
    layout.addWidget(b)
    return b


def panel(layout, stretch=0):
    frame = QFrame()
    frame.setObjectName("panel")
    layout.addWidget(frame, stretch)
    v = QVBoxLayout(frame)
    v.setContentsMargins(18, 15, 18, 15)
    v.setSpacing(10)
    return v


def group(layout, values, selected, callback):
    g = QButtonGroup(layout)
    for name in values:
        b = button(
            layout, name.replace("&", "&&"), lambda checked=False, n=name: callback(n)
        )
        b.setCheckable(True)
        b.setChecked(name == selected)
        g.addButton(b)
    return g


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Facebook Downloader")
        self.resize(1060, 825)
        self.setMinimumSize(925, 700)
        self.worker = self.job = self.image = None
        self.closing = self.online = self.busy = False
        self.settings = QSettings("FacebookDownloader", "Desktop")
        self.opts = {
            k: self.settings.value(k, v, type=type(v)) for k, v in DEFAULTS.items()
        }
        try:
            self.image = read_image(wallpaper())
        except (OSError, ValueError, Image.DecompressionBombError):
            self.opts["mode"] = "Solid Color"
        self.wall = QLabel(self)
        self.wall.setScaledContents(True)
        self.redraw = QTimer(self, singleShot=True)
        self.redraw.timeout.connect(self.paint_wall)
        self.setStyleSheet(stylesheet(self.opts["opacity"]))
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 18, 22, 18)
        body.setSpacing(14)
        header = row(body)
        logo = label("↓", "logo")
        logo.setFixedSize(37, 37)
        logo.setAlignment(Qt.AlignCenter)
        header.addWidget(logo)
        header.addWidget(label("Facebook Downloader", "brand"))
        header.addStretch()
        self.session = label("●  Signed out")
        header.addWidget(self.session)
        button(header, "Settings", lambda: Appearance(self).exec())
        self.login = button(header, "Log in", self.toggle_login)

        inputs = panel(body)
        inputs.addWidget(label("Facebook URL"))
        h = row(inputs)
        self.url = QLineEdit()
        self.url.setPlaceholderText("Paste a profile Reels or Photos tab URL")
        h.addWidget(self.url, 1)
        paste = button(
            h,
            "Paste",
            lambda: self.url.setText(QApplication.clipboard().text().strip()),
        )
        h = row(inputs)
        self.location = QLineEdit(
            self.settings.value("root", str(Path("downloads").resolve()))
        )
        self.folder = QLineEdit()
        self.folder.setReadOnly(True)
        self.limit = QSpinBox()
        self.limit.setRange(0, 2147483647)
        self.limit.setSpecialValueText("All")
        for title, field, weight in [
            ("Save Location", self.location, 5),
            ("Folder Name", self.folder, 4),
            ("Limit", self.limit, 2),
        ]:
            v = QVBoxLayout()
            h.addLayout(v, weight)
            v.addWidget(label(title))
            line = row(v)
            line.addWidget(field)
            if field is self.location:
                browse = button(line, "Browse", self.browse)
        h = row(inputs)
        self.modes = group(h, [SCAN, BOTH, RESUME], BOTH, lambda _: self.validate())
        h.addStretch()
        self.pause_button = button(h, "Pause", self.toggle_pause)
        self.stop_button = button(h, "Stop", self.stop)
        self.start = button(h, "Start", self.start_job)
        self.start.setObjectName("start")
        self.controls = [
            self.url,
            self.location,
            self.limit,
            browse,
            paste,
            *self.modes.buttons(),
        ]
        h = row(body)
        self.metrics = []
        for title, color in (
            ("Discovered", "#edf2ff"),
            ("Downloaded", COLORS["Completed"]),
            ("Skipped", COLORS["Skipped"]),
            ("Failed", COLORS["Failed"]),
        ):
            v = panel(h, 1)
            v.addWidget(label(title))
            count = label("0", "metric")
            count.setStyleSheet(f"font-size:25px;font-weight:700;color:{color}")
            v.addWidget(count)
            self.metrics.append(count)
        area = panel(body, 1)
        h = row(area)
        self.status = label("Ready", "heading")
        h.addWidget(self.status, 1)
        self.speed = label("")
        h.addWidget(self.speed)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(8)
        self.bar.setTextVisible(False)
        area.addWidget(self.bar)
        self.table = MediaView()
        self.model = self.table.items
        h = row(area)
        self.filters = group(
            h,
            ["All", "Downloading", "Completed", "Skipped", "Failed"],
            "All",
            self.filter,
        )
        h.addStretch()
        self.open = button(h, "Open Folder", self.open_folder)
        area.addWidget(self.table, 1)
        self.path = label("")
        self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path.setWordWrap(True)
        body.addWidget(self.path)
        self.url.textChanged.connect(self.changed)
        self.location.textChanged.connect(self.changed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(400)
        self.pump = QTimer(self)
        self.pump.timeout.connect(self.process_events)
        self.watchdog = Watchdog()
        self.reset()
        self.validate()
        self.paint_wall()

    def resizeEvent(self, event):
        self.wall.setGeometry(self.rect())
        self.redraw.start(120)
        super().resizeEvent(event)

    def paint_wall(self):
        self.wall.setGeometry(self.rect())
        self.wall.setPixmap(background(self.image, self.opts, self.size()))

    def browse(self):
        path = QFileDialog.getExistingDirectory(
            self, "Save Location", self.location.text()
        )
        if path:
            self.location.setText(path)
            self.settings.setValue("root", path)

    def filter(self, value):
        self.table.proxy.setFilterRegularExpression(
            {"All": "", "Downloading": "Downloading|Retry"}.get(value, value)
        )

    def reset(self):
        self.model.clear()
        self.counts = Counter()
        self.speeds = {}
        self.phase = "Ready"
        self.started = None
        self.elapsed = 0
        self.status.setText("Ready")
        self.filters.buttons()[0].click()
        self.refresh()

    def changed(self):
        if not self.busy:
            self.job = None
            self.reset()
            self.validate()

    def selection(self):
        source = parse(self.url.text())
        root = Path(self.location.text().strip()).expanduser()
        if not root.is_absolute():
            raise ValueError
        return Job(
            source,
            root,
            self.modes.checkedButton().text().replace("&&", "&"),
            self.limit.value() or None,
        )

    def validate(self):
        try:
            job = self.selection()
        except (ValueError, RuntimeError):
            job = None
        self.folder.setText(str(job.folder) if job else "Auto")
        self.folder.setCursorPosition(0)
        self.folder.setToolTip(self.folder.text())
        self.path.setText(
            str(job.root / job.folder)
            + ("  ·  TXT → " + str(job.root) if job.mode == SCAN else "")
            if job
            else "Enter one profile Reels or Photos tab URL and an absolute save location."
        )
        locked = self.busy or bool(
            self.worker and (not self.online or self.worker.ending or self.worker.blocked)
        )
        for w in self.controls:
            w.setEnabled(not locked)
        self.start.setEnabled(bool(job) and not locked)
        self.stop_button.setEnabled(
            self.busy and bool(self.worker) and not self.worker.ending
            and not self.worker.blocked and not self.worker.cancelled.is_set()
        )
        self.pause_button.setEnabled(self.online and self.stop_button.isEnabled())
        self.pause_button.setText("Continue" if self.worker and self.worker.paused.is_set() else "Pause")
        self.login.setEnabled(not (self.worker and self.worker.ending))
        self.open.setEnabled(bool(job))
        self.login.setText("Log out" if self.worker else "Log in")
        self.session.setText(
            "●  Check access"
            if self.worker and self.worker.blocked
            else "●  Signed in"
            if self.online
            else "●  Signing in…"
            if self.worker
            else "●  Signed out"
        )
        self.session.setStyleSheet("color:#50dfad" if self.online else "color:#a9b8d1")

    def open_folder(self):
        job = self.selection()
        path = job.root if job.mode == SCAN else job.root / job.folder
        if not path.is_dir() or not QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path))
        ):
            self.status.setText("Folder unavailable · Start a task to create it")

    def toggle_login(self):
        if self.worker:
            self.close_session()
        else:
            self.connect_browser(None)

    def connect_browser(self, job):
        self.worker = Worker(job)
        self.pump.start(30)
        self.watchdog.start()
        self.status.setText("Sign in manually in Chromium")
        self.worker.start()
        self.validate()

    def start_job(self):
        self.job = self.selection()
        self.settings.setValue("root", str(self.job.root))
        self.reset()
        self.busy = True
        # Defer new local FFmpeg previews while the engine is busy.
        self.table.timer.stop()
        self.started = time.monotonic()
        if self.online:
            self.worker.submit(self.job)
            self.validate()
        else:
            self.connect_browser(self.job)

    def toggle_pause(self):
        if self.worker and self.busy and self.online:
            if self.worker.paused.is_set():
                self.worker.paused.clear()
                self.status.setText(self.phase)
            else:
                self.worker.paused.set()
                self.status.setText("Pausing after the current step…")
            self.validate()

    def stop(self):
        if self.worker and self.busy:
            self.status.setText("Stopping task…")
            self.worker.stop()
            self.validate()

    def close_session(self):
        if self.worker:
            self.status.setText("Closing session…")
            self.worker.shutdown()
            self.validate()
            self.stop_button.setEnabled(False)
            self.login.setEnabled(False)
            self.start.setEnabled(False)

    def process_events(self):
        # No Qt calls from yt-dlp threads. Leave time for paint/input even
        # when thousands of cached items are reported at once.
        worker = self.worker
        if worker is None:
            return
        self.watchdog.beat(
            self.phase if self.busy else "Idle", self.counts["Completed"]
        )
        deadline = time.monotonic() + 0.008
        for _ in range(100):
            try:
                key, args = worker.events.get_nowait()
            except Empty:
                if not worker.is_alive() and worker.events.empty():
                    self.disconnected()
                return
            self.receive(key, args)
            if time.monotonic() >= deadline:
                return

    def disconnected(self):
        self.pump.stop()
        self.watchdog.stop()
        message = self.worker.message
        self.worker = None
        self.online = False
        self.finish(message)
        if self.closing:
            self.close()

    def finish(self, status):
        for item, state, _, _ in self.model.rows:
            if state in ("Downloading", "Retry"):
                self.model.update(item, "Stopped")
        self.busy = False
        self.table.timer.start()
        if self.phase == "Downloading":
            remaining = len(self.model.rows) - sum(self.counts[k] for k in ("Completed", "Skipped", "Failed"))
            if remaining:
                status += f" · Unprocessed {remaining}"
        self.status.setText(status)
        self.speeds.clear()
        self.status.setToolTip(status)
        self.validate()
        self.refresh()
        self.started = None

    def receive(self, key, args):
        if not self.worker or self.worker.ending:
            return
        if key == "online":
            self.online = True
            self.status.setText("Ready")
            self.validate()
        elif key == "paused":
            self.status.setText("Paused" if args[0] else self.phase)
        elif key == "phase":
            self.phase = args[0]
            self.status.setText(self.phase)
            if self.phase == "Scanned":
                for r in self.model.rows:
                    r[1] = "Scanned"
                self.model.layoutChanged.emit()
        elif key == "found":
            self.model.add(args[0])
        elif key == "transfer":
            item, n, total, speed = args
            if item in self.speeds:
                self.speeds[item] = speed
                self.model.update(
                    item,
                    "Downloading",
                    None,
                    f"{min(99, 100 * n / total):.0f}%"
                    if total
                    else f"{n / 1048576:.1f} MB",
                )
        elif key == "item":
            item, state, *_ = args
            if state == "Downloading":
                self.speeds[item] = 0
            else:
                self.speeds.pop(item, None)
            self.model.update(*args)
            self.counts[state] += 1
        elif key == "blocked":
            self.online = False
            self.finish(f"{args[0]} · Check Chromium. Log out before restarting.")
        elif key == "done":
            self.finish(args[0])

    def refresh(self):
        total = len(self.model.rows)
        nums = [self.counts[k] for k in ("Completed", "Skipped", "Failed")]
        for w, n in zip(self.metrics, [total, *nums], strict=True):
            w.setText(f"{n:,}")
        n = total if self.phase == "Scanned" else sum(nums)
        unknown = self.busy and self.phase != "Downloading"
        self.bar.setRange(0, 0 if unknown else max(total, 1))
        self.bar.setValue(n)
        if self.started:
            self.elapsed = int(time.monotonic() - self.started)
        rate = sum(self.speeds.values()) / 1048576
        speed = f"{rate:.1f} MB/s   ·   " if rate and self.busy else ""
        progress = (
            f"{total} found"
            if unknown
            else f"{n}/{total}  ({100 * n / total:.1f}%)"
            if total
            else "0 items"
        )
        self.speed.setText(
            f"{speed}{progress}   ·   {self.elapsed // 60:02d}:{self.elapsed % 60:02d}"
        )

    def closeEvent(self, event):
        if self.worker:
            event.ignore()
            self.closing = True
            self.close_session()
            return
        self.table.shutdown()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Facebook Downloader")
    app.setStyle("Fusion")
    w = Window()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
