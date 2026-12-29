"""One independent SQLite history per profile tab."""

import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .model import TABS, Media, clean_name

FOLDERS = {"reel": "Reels", "photo": "Photos"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    kind TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, original_url TEXT NOT NULL,
    filename TEXT, quality TEXT, size INTEGER, downloaded_at TEXT,
    status TEXT NOT NULL, PRIMARY KEY(kind,id)
)
"""


def quality_of(path, item):
    pattern = r"\d+p" if item.kind == "reel" else r"\d+x\d+"
    match = re.search(rf"-({pattern})-{re.escape(item.id)}$", path.stem)
    return match[1] if match else None


class History:
    def __init__(self, output: Path):
        self.output = output.resolve()
        self.active = self.db = None

    def destination(self, source):
        if source.kind not in TABS or not re.fullmatch(
            r"[a-zA-Z0-9.]{1,64}", source.id
        ):
            raise ValueError("Invalid profile tab")
        folder = self.output / f"Profile_{source.id}" / FOLDERS[TABS[source.kind]]
        if folder.resolve() != folder or (folder / "history.sqlite3").is_symlink():
            raise OSError("Unsafe history location")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def close(self):
        if self.db is not None:
            self.db.close()
            self.active = self.db = None

    def _use(self, source):
        if self.active == source:
            return
        folder = self.destination(source)
        self.close()
        self.db = sqlite3.connect(folder / "history.sqlite3")
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute(SCHEMA)
        except sqlite3.Error:
            self.close()
            raise
        self.active = source
        self.folder = folder

    def add(self, source, name, items):
        self._use(source)
        display = clean_name(name)
        with self.db:
            self.db.executemany(
                """INSERT INTO media(kind,id,name,original_url,status)
                VALUES(?,?,?,?,'Pending')
                ON CONFLICT(kind,id) DO UPDATE SET name=excluded.name""",
                ((item.kind, item.id, display, item.url) for item in items),
            )

    def _rows(self, source):
        self._use(source)
        return self.db.execute(
            "SELECT kind,id,name,status,filename,size FROM media WHERE kind=? ORDER BY rowid",
            (TABS[source.kind],),
        )

    def items(self, source):
        return [
            (Media(row["kind"], row["id"]), row["name"]) for row in self._rows(source)
        ]

    def _path(self, filename):
        relative = Path(filename)
        path = self.output / relative
        if (
            relative.anchor
            or ".." in relative.parts
            or path.parent != self.folder
            or path.is_symlink()
            or self.folder.resolve() != self.folder
        ):
            raise OSError("Invalid media path")
        return path

    def _valid(self, row):
        if not row or row["status"] != "Completed" or not row["filename"]:
            return False
        path = self._path(row["filename"])
        try:
            return path.is_file() and path.stat().st_size == row["size"] > 0
        except FileNotFoundError:
            return False

    def done(self, source, item):
        self._use(source)
        return self._valid(
            self.db.execute(
                "SELECT status,filename,size FROM media WHERE kind=? AND id=?",
                (item.kind, item.id),
            ).fetchone()
        )

    def pending(self, source, limit=None):
        pending = []
        found = False
        for row in self._rows(source):
            found = True
            if not self._valid(row):
                pending.append((Media(row["kind"], row["id"]), row["name"]))
                if len(pending) == limit:
                    break
        if not found:
            raise ValueError(
                "No saved scan for this source. Run without --resume first."
            )
        return pending

    def finish(self, source, item, path):
        self._use(source)
        relative = path.relative_to(self.output).as_posix()
        path = self._path(relative)
        size = path.stat().st_size
        if size <= 0 or not path.is_file():
            raise OSError("Empty media file")
        with self.db:
            result = self.db.execute(
                """UPDATE media SET filename=?,quality=?,size=?,
                downloaded_at=?,status='Completed' WHERE kind=? AND id=?""",
                (
                    relative,
                    quality_of(path, item),
                    size,
                    datetime.now(UTC).isoformat(),
                    item.kind,
                    item.id,
                ),
            )
            if result.rowcount != 1:
                raise ValueError("Missing local scan record")

    def failed(self, source, item):
        self._use(source)
        with self.db:
            self.db.execute(
                "UPDATE media SET status='Failed' WHERE kind=? AND id=?",
                (item.kind, item.id),
            )
