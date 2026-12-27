"""Local media index shared by all sources in an output directory."""

import sqlite3
from pathlib import Path

from .model import TABS, Media, clean_name, target_url


def scan_key(source):
    # Old tab scans may include unrelated page links. Retain the media table
    # for deduplication without resuming unverified legacy candidates.
    prefix = "grid-v1:" if source.kind in TABS else ""
    return prefix + target_url(source)


class History:
    def __init__(self, output: Path):
        output.mkdir(parents=True, exist_ok=True)
        self.output = output.resolve()
        self.db = sqlite3.connect(output / "history.sqlite3")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS media (
            kind TEXT, id TEXT, name TEXT, filename TEXT, size INTEGER,
            PRIMARY KEY(kind, id)
        );
        CREATE TABLE IF NOT EXISTS source_names (
            source TEXT PRIMARY KEY, display_name TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sources (
            source TEXT, kind TEXT, id TEXT, PRIMARY KEY(source, kind, id)
        );
        """)

    def destination(self, source):
        if source.kind not in TABS:
            return self.output
        folder = "Reels" if source.kind == "reels_tab" else "Photos"
        path = self.output / f"Profile_{source.id}" / folder
        if not path.resolve().is_relative_to(self.output):
            raise OSError("Destination outside output directory")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def add(self, source, name, items):
        key = scan_key(source)
        display = clean_name(name)
        with self.db:
            self.db.execute(
                """INSERT INTO source_names VALUES(?,?)
                   ON CONFLICT(source) DO UPDATE SET display_name=excluded.display_name""",
                (key, display),
            )
            for item in items:
                self.db.execute(
                    "INSERT OR IGNORE INTO media(kind,id,name) VALUES(?,?,?)",
                    (item.kind, item.id, display),
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO sources VALUES(?,?,?)",
                    (key, item.kind, item.id),
                )

    def items(self, source):
        rows = self.db.execute(
            """SELECT kind,id,COALESCE(display_name,name)
                FROM sources JOIN media USING(kind,id)
                LEFT JOIN source_names USING(source)
                                  WHERE source=? ORDER BY sources.rowid""",
            (scan_key(source),),
        )
        return [(Media(kind, mid), name) for kind, mid, name in rows]

    def done(self, item):
        row = self.db.execute(
            "SELECT filename, size FROM media WHERE kind=? AND id=?",
            (item.kind, item.id),
        ).fetchone()
        if not row or not row[0]:
            return False
        relative = Path(row[0])
        if relative.anchor or ".." in relative.parts:
            return False
        path = self.output / relative
        try:
            return (
                path.resolve().is_relative_to(self.output)
                and path.is_file()
                and path.stat().st_size == row[1] > 0
            )
        except FileNotFoundError:
            return False

    def finish(self, item, path):
        with self.db:
            self.db.execute(
                "UPDATE media SET filename=?,size=? WHERE kind=? AND id=?",
                (
                    path.relative_to(self.output).as_posix(),
                    path.stat().st_size,
                    item.kind,
                    item.id,
                ),
            )

    def close(self):
        self.db.close()
