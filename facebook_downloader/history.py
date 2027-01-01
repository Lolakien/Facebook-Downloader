"""One independent SQLite history per profile tab."""

import hashlib
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp

from .media import place
from .model import TABS, Media, clean_name

FOLDERS = {"reel": "Reels", "photo": "Photos"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    kind TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, original_url TEXT NOT NULL,
    filename TEXT, quality TEXT, size INTEGER, downloaded_at TEXT,
    status TEXT NOT NULL, PRIMARY KEY(kind,id)
)
"""


def profile_folder(source):
    if source.kind not in TABS or not re.fullmatch(r"[a-zA-Z0-9.]{1,64}", source.id):
        raise ValueError("Invalid profile tab")
    return Path(f"Profile_{source.id}") / FOLDERS[TABS[source.kind]]


def quality_of(path, item):
    pattern = r"\d+p" if item.kind == "reel" else r"\d+x\d+"
    match = re.search(rf"-({pattern})-{re.escape(item.id)}$", path.stem)
    return match[1] if match else None


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class History:
    def __init__(self, output: Path):
        self.output = output.resolve()
        self.active = self.db = None

    def destination(self, source):
        folder = self.output / profile_folder(source)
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
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute(SCHEMA)
                if not any(
                    r[1] == "sha256" for r in self.db.execute("PRAGMA table_info(media)")
                ):
                    self.db.execute("ALTER TABLE media ADD COLUMN sha256 TEXT")
                self.db.execute("""CREATE TABLE IF NOT EXISTS publishing(
                    kind TEXT, id TEXT, filename TEXT, sha256 TEXT,
                    PRIMARY KEY(kind,id))""")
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
            "SELECT kind,id,name,status,filename,size,sha256 FROM media WHERE kind=? ORDER BY rowid",
            (TABS[source.kind],),
        )

    def items(self, source):
        return [(Media(row["kind"], row["id"]), row["name"]) for row in self._rows(source)]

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

    def _valid_path(self, row) -> Path | None:
        if not row or row["status"] != "Completed" or not row["filename"]:
            return None
        path = self._path(row["filename"])
        try:
            if path.is_file() and path.stat().st_size == row["size"] > 0:
                # Pre-upgrade rows have only a recorded size. Do not silently
                # certify their present contents as the original download.
                if not row["sha256"] or digest(path) == row["sha256"]:
                    return path
        except FileNotFoundError:
            return None
        return None

    def completed_path(self, source, item) -> Path | None:
        self._use(source)
        row = self.db.execute(
            "SELECT status,filename,size,sha256 FROM media WHERE kind=? AND id=?",
            (item.kind, item.id),
        ).fetchone()
        return self._valid_path(row)

    def done(self, source, item):
        return self.completed_path(source, item) is not None

    def pending(self, source, limit=None):
        return [record for record in self.check_history(source, limit) if record is not None]

    def check_history(self, source, limit=None):
        """Yield once per checked file so the GUI can service Stop between hashes."""
        remaining = limit
        found = False
        for row in self._rows(source):
            found = True
            if self._valid_path(row) is None:
                yield Media(row["kind"], row["id"]), row["name"]
                if remaining is not None:
                    remaining -= 1
                    if not remaining:
                        break
            else:
                yield None
        if not found:
            raise ValueError("No saved scan for this source. Run without --resume first.")

    def recover(self, source, item):
        """Finalize a verified publication interrupted between file and DB commit."""
        self._use(source)
        row = self.db.execute(
            "SELECT filename,sha256 FROM publishing WHERE kind=? AND id=?", (item.kind, item.id)
        ).fetchone()
        if row:
            target = self._path(row["filename"])
            if target.is_file() and digest(target) == row["sha256"]:
                self.finish(source, item, target)
                return target
        return None

    def install(self, source, item, staged):
        self._use(source)
        if staged.parent == self.folder:
            # Older transfer implementations return a final path.
            self.finish(source, item, staged)
            return staged
        if (
            staged.parent.parent != self.folder
            or staged.is_symlink()
            or not staged.is_file()
            or not staged.stat().st_size
        ):
            raise OSError("Invalid staging file")
        target = self.folder / staged.name
        relative = target.relative_to(self.output).as_posix()
        self._path(relative)
        checksum = digest(staged)
        key = (item.kind, item.id)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT status,filename,size,sha256 FROM media WHERE kind=? AND id=?", key
            ).fetchone()
            if not row or self._valid_path(row) is not None:
                raise FileExistsError("Scan entry missing or already completed")
            if target.exists() and (relative != row["filename"] or not target.is_file()):
                raise FileExistsError("Unmanaged destination")
            self.db.execute(
                "INSERT OR REPLACE INTO publishing VALUES(?,?,?,?)", (*key, relative, checksum)
            )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            intent = self.db.execute(
                "SELECT filename,sha256 FROM publishing WHERE kind=? AND id=?", key
            ).fetchone()
            if not intent or tuple(intent) != (relative, checksum):
                raise FileExistsError("Publication superseded")
            self._path(relative)
            if target.exists():
                if relative != row["filename"] or not target.is_file() or self._valid_path(row):
                    raise FileExistsError("Conflicting destination")
                backup = Path(mkdtemp(prefix=".backup-", dir=self.folder)) / target.name
                target.rename(backup)
            place(staged, target)
            if digest(target) != checksum:
                raise OSError("Published file mismatch")
            self.finish(source, item, target, checksum=checksum)
        return target

    def finish(self, source, item, path, *, checksum=None):
        self._use(source)
        relative = path.relative_to(self.output).as_posix()
        path = self._path(relative)
        size = path.stat().st_size
        if size <= 0 or not path.is_file():
            raise OSError("Empty media file")
        with self.db:
            result = self.db.execute(
                """UPDATE media SET filename=?,quality=?,size=?,
                downloaded_at=?,sha256=?,status='Completed' WHERE kind=? AND id=?""",
                (
                    relative,
                    quality_of(path, item),
                    size,
                    datetime.now(UTC).isoformat(),
                    checksum or digest(path),
                    item.kind,
                    item.id,
                ),
            )
            if result.rowcount != 1:
                raise ValueError("Missing local scan record")
            self.db.execute(
                "DELETE FROM publishing WHERE kind=? AND id=?", (item.kind, item.id)
            )

    def failed(self, source, item):
        self._use(source)
        with self.db:
            self.db.execute(
                "UPDATE media SET status='Failed' WHERE kind=? AND id=? AND status!='Completed'",
                (item.kind, item.id),
            )
