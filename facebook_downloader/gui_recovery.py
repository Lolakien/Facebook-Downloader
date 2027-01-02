"""Offer a saved GUI batch without opening Chromium or reading any media."""

import sqlite3
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from .recovery import BOTH, RecoveryError


def recovery_path():
    folder = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    return Path(folder) / "recovery.sqlite3"


def lock_task(ticket):
    lock = QLockFile(str(ticket.path) + f".{ticket.key}.lock")
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise RecoveryError("Task in use or unavailable. Check other app windows.")
    return lock


class RecoveryDialog(QDialog):
    def __init__(self, parent, tasks):
        super().__init__(parent)
        self.tasks = list(tasks)
        self.setWindowTitle("Unfinished Downloads")
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        heading = QLabel("Unfinished downloads")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        self.listing = QListWidget()
        self.listing.setStyleSheet(
            "QListWidget{background:#101623} QListWidget::item{padding:8px}"
        )
        for task in tasks:
            job = task.job
            self.listing.addItem(f"{job.folder}   ·   {task.started} UTC")
        self.listing.setMaximumHeight(135)
        layout.addWidget(self.listing)
        self.details = QLabel()
        self.details.setTextFormat(Qt.PlainText)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.discard = QPushButton("Discard Task")
        self.discard.clicked.connect(self.confirm_discard)
        buttons.addWidget(self.discard)
        buttons.addStretch()
        later = QPushButton("Later")
        later.clicked.connect(self.reject)
        buttons.addWidget(later)
        self.resume = QPushButton("Resume")
        self.resume.setObjectName("start")
        self.resume.setDefault(True)
        self.resume.clicked.connect(self.accept)
        buttons.addWidget(self.resume)
        self.listing.currentRowChanged.connect(self.describe)
        self.listing.setCurrentRow(0)

    @property
    def selected(self):
        return self.tasks[self.listing.currentRow()]

    def describe(self, index):
        if index < 0:
            return
        task = self.tasks[index]
        job = task.job
        if task.total is None:
            status = (
                "Restart the scan with the original limit."
                if job.mode == BOTH
                else "Recheck pending items in the original history."
            )
        else:
            status = (
                f"Last saved progress   {task.completed:,} / {task.total:,}   ·   "
                f"Remaining   {task.total - task.completed:,}\n"
                "Files will be verified again. "
            )
            status += (
                "Partial Reels will resume if the server confirms the same stream. Otherwise the stream will restart."
                if job.source.kind == "reels_tab"
                else "Incomplete photos will restart."
            )
        self.details.setText(
            f"{job.mode}   ·   Limit {job.limit or 'All'}\n{job.root / job.folder}\n\n{status}"
        )

    def confirm_discard(self):
        answer = QMessageBox.question(
            self,
            "Discard task?",
            "Remove this task and its temporary cache? Saved files and download history will be kept.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        ticket = self.selected.job.ticket
        try:
            lock = lock_task(ticket)
            try:
                ticket.discard()
            finally:
                lock.unlock()
        except (OSError, sqlite3.Error, RecoveryError):
            QMessageBox.warning(
                self, "Unfinished Downloads", "Task in use or unavailable."
            )
            return
        index = self.listing.currentRow()
        self.listing.blockSignals(True)
        self.listing.takeItem(index)
        self.tasks.pop(index)
        self.listing.blockSignals(False)
        if not self.tasks:
            self.reject()
            return
        self.listing.setCurrentRow(min(index, len(self.tasks) - 1))
        self.describe(self.listing.currentRow())
