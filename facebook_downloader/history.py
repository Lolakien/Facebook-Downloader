"""Folder histories, with a rebuildable, library-wide file locator."""

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .model import TABS, Media, clean_name

FOLDERS = {"reel": "Reels", "photo": "Photos"}
LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS local.media (
    kind TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, original_url TEXT NOT NULL,
    filename TEXT, quality TEXT, size INTEGER, downloaded_at TEXT,
    status TEXT NOT NULL, moved_to TEXT, PRIMARY KEY(kind,id)
)
"""
INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
    kind TEXT, id TEXT, profile TEXT, path TEXT, size INTEGER,
    PRIMARY KEY(kind,id,profile)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS moves (
    kind TEXT, id TEXT, profile TEXT, src TEXT, dst TEXT, size INTEGER,
    PRIMARY KEY(kind,id)
);
"""


def folder_key(source):
    return TABS.get(source.kind, source.kind), source.id if source.kind in TABS else ""


def quality_of(path, item):
    pattern = r"\d+p" if item.kind == "reel" else r"\d+x\d+"
    match = re.search(rf"-({pattern})-{re.escape(item.id)}$", path.stem)
    return match[1] if match else None


class History:
    """One active source at a time. SQLite ATTACH commits both indexes together."""

    def __init__(self, output: Path):
        output.mkdir(parents=True, exist_ok=True)
        self.output = output.resolve()
        self.active = None
        index = self.output / "global_index.sqlite3"
        if index.is_symlink():
            raise OSError("Unsafe index location")
        self.db = sqlite3.connect(index)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript(INDEX_SCHEMA)
            if not self.db.execute(
                "SELECT 1 FROM settings WHERE key='initialized'"
            ).fetchone():
                self._rebuild()
                with self.db:
                    self.db.execute("INSERT INTO settings VALUES ('initialized')")
            if (
                self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='relocations'"
                ).fetchone()
                and self.db.execute("SELECT 1 FROM relocations LIMIT 1").fetchone()
            ):
                raise OSError(
                    "Finish interrupted migration on feature/manual-session first."
                )
            self._recover_moves()
        except BaseException:
            self.close()
            raise

    def _folder(self, kind, profile):
        folder = self.output
        if profile:
            if not re.fullmatch(r"[a-zA-Z0-9.]{1,64}", profile):
                raise ValueError("Invalid profile")
            folder /= f"Profile_{profile}"
        folder /= FOLDERS[kind]
        if folder.resolve() != folder or (folder / "history.sqlite3").is_symlink():
            raise OSError("Unsafe history location")
        return folder

    def destination(self, source):
        folder = self._folder(*folder_key(source))
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _use(self, source):
        key = folder_key(source)
        if self.active == key:
            return
        folder = self.destination(source)
        if self.active is not None:
            self.db.execute("DETACH DATABASE local")
            self.active = None
        self.db.execute(
            "ATTACH DATABASE ? AS local", (str(folder / "history.sqlite3"),)
        )
        self.db.execute(LOCAL_SCHEMA)
        self.active = key

    def _rebuild(self):
        """Only inspect existing folder databases when creating a new index."""
        for pattern in ("*/history.sqlite3", "Profile_*/*/history.sqlite3"):
            for file in self.output.glob(pattern):
                folder = file.parent
                if folder.name not in FOLDERS.values():
                    continue
                profile = "" if folder.parent == self.output else folder.parent.name[8:]
                kind = "reel" if folder.name == "Reels" else "photo"
                if folder != self._folder(kind, profile):
                    continue
                self.db.execute("ATTACH DATABASE ? AS existing", (str(file),))
                try:
                    with self.db:
                        self.db.execute(
                            """INSERT OR REPLACE INTO locations
                            SELECT kind,id,?,filename,size FROM existing.media
                            WHERE status='Completed' AND kind=?""",
                            (profile, kind),
                        )
                finally:
                    self.db.execute("DETACH DATABASE existing")

    def add(self, source, name, items):
        self._use(source)
        display = clean_name(name)
        with self.db:
            self.db.executemany(
                """INSERT INTO local.media(kind,id,name,original_url,status)
                VALUES(?,?,?,?,'Pending')
                ON CONFLICT(kind,id) DO UPDATE SET name=excluded.name""",
                ((item.kind, item.id, display, item.url) for item in items),
            )

    def items(self, source):
        self._use(source)
        sql = "SELECT kind,id,name FROM local.media WHERE kind=?"
        args = [self.active[0]]
        if source.kind not in TABS:
            sql += " AND id=?"
            args.append(source.id)
        return [
            (Media(k, i), name)
            for k, i, name in self.db.execute(sql + " ORDER BY rowid", args)
        ]

    def pending(self, source, limit=None):
        """Check a profile in scan order with one index join, stopping at the limit."""
        if source.kind not in TABS:
            known = self.items(source)
            if known:
                return [] if self.done(source, source) else known
        else:
            self._use(source)
            kind, profile = self.active
            rows = self.db.execute(
                """
                SELECT m.kind,m.id,m.name,l.profile,l.path,l.size
                FROM local.media m LEFT JOIN main.locations l
                ON l.kind=m.kind AND l.id=m.id AND l.profile=?
                WHERE m.kind=? ORDER BY m.rowid
            """,
                (profile, kind),
            )
            pending = []
            found = False
            for row in rows:
                found = True
                if row["path"] is None or not self._valid(row):
                    pending.append((Media(kind, row["id"]), row["name"]))
                    if len(pending) == limit:
                        break
            if found:
                return pending
        raise ValueError("No saved scan for this source. Run without --resume first.")

    def _path(self, kind, profile, relative):
        path = self.output / relative
        if (
            Path(relative).anchor
            or ".." in Path(relative).parts
            or path.parent != self._folder(kind, profile)
            or path.is_symlink()
        ):
            raise OSError("Invalid media path")
        return path

    def _valid(self, row):
        path = self._path(row["kind"], row["profile"], row["path"])
        try:
            return path.is_file() and path.stat().st_size == row["size"] > 0
        except FileNotFoundError:
            return False

    def _locations(self, item, profile=""):
        if profile:
            # Never enumerate unrelated Profiles when resolving a Profile tab.
            return self.db.execute(
                "SELECT * FROM locations WHERE kind=? AND id=? AND profile IN (?, '')",
                (item.kind, item.id, profile),
            ).fetchall()
        return self.db.execute(
            "SELECT * FROM locations WHERE kind=? AND id=?", (item.kind, item.id)
        ).fetchall()

    def done(self, source, item):
        """A Profile accepts only its own copy. Single accepts any valid copy."""
        _, profile = folder_key(source)
        return any(
            (not profile or row["profile"] == profile) and self._valid(row)
            for row in self._locations(item, profile)
        )

    def _record(self, item, path, downloaded_at):
        size = path.stat().st_size
        if size <= 0 or not path.is_file():
            raise OSError("Empty media file")
        relative = path.relative_to(self.output).as_posix()
        self._path(item.kind, self.active[1], relative)
        result = self.db.execute(
            """UPDATE local.media SET filename=?,quality=?,size=?,
            downloaded_at=?,status='Completed',moved_to=NULL WHERE kind=? AND id=?""",
            (relative, quality_of(path, item), size, downloaded_at, item.kind, item.id),
        )
        if result.rowcount != 1:
            raise ValueError("Missing local scan record")
        self.db.execute(
            "INSERT OR REPLACE INTO locations VALUES(?,?,?,?,?)",
            (item.kind, item.id, self.active[1], relative, size),
        )

    def finish(self, source, item, path):
        self._use(source)
        with self.db:
            self._record(item, path, datetime.now(UTC).isoformat())

    def failed(self, source, item):
        self._use(source)
        with self.db:
            self.db.execute(
                "UPDATE local.media SET status='Failed' WHERE kind=? AND id=?",
                (item.kind, item.id),
            )

    def prepare(self, source, item, name):
        """Decide just before download. Never called for --scan-only."""
        self._use(source)
        kind, profile = self.active
        rows = self._locations(item, profile)
        for row in rows:
            if (not profile or row["profile"] == profile) and self._valid(row):
                if not profile and row["profile"]:
                    with self.db:
                        self.db.execute(
                            """UPDATE local.media SET status='Skipped'
                            WHERE kind=? AND id=? AND status NOT IN ('Moved','Completed')""",
                            (kind, item.id),
                        )
                return "skipped"
        if profile:
            for row in rows:
                if not row["profile"] and self._valid(row):
                    src = self._path(kind, "", row["path"])
                    quality = quality_of(src, item)
                    if not quality:
                        raise ValueError("Cannot confirm media quality for move")
                    target = clean_name(name or f"Profile_{profile}")
                    dst = (
                        self.destination(source)
                        / f"{target}-{quality}-{item.id}{src.suffix}"
                    )
                    with self._single_history(item, src, row["size"]) as date:
                        self._promote(item, profile, src, dst, row["size"], date)
                    return "moved"
        return "download"

    @contextmanager
    def _single_history(self, item, src, size):
        single = self._folder(item.kind, "") / "history.sqlite3"
        if not single.is_file():
            raise ValueError("Cannot confirm Single history")
        self.db.execute("ATTACH DATABASE ? AS single_db", (str(single),))
        try:
            record = self.db.execute(
                """SELECT downloaded_at FROM single_db.media
                WHERE kind=? AND id=? AND filename=? AND size=? AND status='Completed'""",
                (item.kind, item.id, src.relative_to(self.output).as_posix(), size),
            ).fetchone()
            if not record:
                raise ValueError("Cannot confirm Single history")
            yield record[0]
        finally:
            self.db.execute("DETACH DATABASE single_db")

    def _promote(self, item, profile, src, dst, size, date):
        if dst.exists() or dst.is_symlink():
            raise FileExistsError(dst)
        allowed = (
            {".mp4", ".mkv", ".mov", ".webm"}
            if item.kind == "reel"
            else {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif"}
        )
        if src.suffix.lower() not in allowed:
            raise ValueError("Unsupported file for move")
        # Persist intent before touching either file. Never overwrite a collision.
        with self.db:
            self.db.execute(
                "INSERT INTO moves VALUES(?,?,?,?,?,?)",
                (
                    item.kind,
                    item.id,
                    profile,
                    src.relative_to(self.output).as_posix(),
                    dst.relative_to(self.output).as_posix(),
                    size,
                ),
            )
        try:
            if os.name == "nt":
                src.rename(dst)  # Windows refuses an existing destination.
            else:
                os.link(src, dst)
        except OSError:
            with self.db:
                self._forget_move(item)
            raise
        self._complete_move(item, src, dst, size, date)

    def _forget_move(self, item):
        self.db.execute("DELETE FROM moves WHERE kind=? AND id=?", (item.kind, item.id))

    def _complete_move(self, item, src, dst, size, date):
        if not dst.is_file() or dst.stat().st_size != size or dst.is_symlink():
            raise OSError("Cannot validate moved file")
        if src.exists():
            if not src.samefile(dst):
                raise FileExistsError(dst)
            src.unlink()
        with self.db:
            self._record(item, dst, date)
            self.db.execute(
                """UPDATE single_db.media SET status='Moved',moved_to=?
                WHERE kind=? AND id=?""",
                (dst.relative_to(self.output).as_posix(), item.kind, item.id),
            )
            self.db.execute(
                "DELETE FROM locations WHERE kind=? AND id=? AND profile=''",
                (item.kind, item.id),
            )
            self._forget_move(item)

    def _recover_moves(self):
        for kind, mid, profile, old, new, size in self.db.execute(
            "SELECT * FROM moves"
        ).fetchall():
            item = Media(kind, mid)
            src = self._path(kind, "", old)
            dst = self._path(kind, profile, new)
            if not dst.exists() and src.exists():
                with self.db:
                    self._forget_move(item)
                continue
            self._use(Media("reels_tab" if kind == "reel" else "photos", profile))
            with self._single_history(item, src, size) as date:
                self._complete_move(item, src, dst, size, date)

    def close(self):
        self.db.close()
