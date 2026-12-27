"""Canonical Facebook links, Windows filenames and local, resumable history."""

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = "https://www.facebook.com"
HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com"}
TABS = {"reels_tab": "reel", "photos": "photo"}


@dataclass(frozen=True)
class Media:
    kind: str
    id: str

    @property
    def url(self):
        path = f"reel/{self.id}" if self.kind == "reel" else f"photo.php?fbid={self.id}"
        return f"{ROOT}/{path}"


def parse_link(url):
    """Accept only unambiguous Facebook IDs. Never reuse an input URL as a target."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme != "https" or p.netloc.lower() not in HOSTS:
        return None
    q = parse_qs(p.query, keep_blank_values=True)
    path = p.path.rstrip("/")
    if path == "/profile.php" and len(q.get("sk", [])) == 1:
        key, kind = "id", q["sk"][0]
        if kind not in TABS:
            return None
    elif path in ("/photo.php", "/photo"):
        key, kind = "fbid", "photo"
    elif match := re.fullmatch(r"/reels?/([0-9]{1,30})", path):
        return Media("reel", match[1])
    elif match := re.fullmatch(r"/[^/]+/photos/(?:[^/]+/)?([0-9]{1,30})", path):
        return Media("photo", match[1])
    else:
        return None
    values = q.get(key, [])
    if len(values) == 1 and re.fullmatch(r"[0-9]{1,30}", values[0]):
        return Media(kind, values[0])
    return None


def target_url(target):
    if target.kind in TABS:
        return f"{ROOT}/profile.php?id={target.id}&sk={target.kind}"
    return target.url


def clean_name(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name)
    return " ".join(name.split())[:70].strip(" .") or "Facebook"


def scan_key(source):
    # Old tab scans may include unrelated page links. Retain the media table
    # for deduplication without resuming unverified legacy candidates.
    prefix = "grid-v1:" if source.kind in TABS else ""
    return prefix + target_url(source)


class History:
    def __init__(self, output: Path):
        output.mkdir(parents=True, exist_ok=True)
        self.output = output
        self.db = sqlite3.connect(output / "history.sqlite3")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS media (
            kind TEXT, id TEXT, name TEXT, filename TEXT, size INTEGER,
            PRIMARY KEY(kind, id)
        );
        CREATE TABLE IF NOT EXISTS sources (
            source TEXT, kind TEXT, id TEXT, PRIMARY KEY(source, kind, id)
        );
        """)

    def add(self, source, name, items):
        with self.db:
            for item in items:
                self.db.execute(
                    "INSERT OR IGNORE INTO media(kind,id,name) VALUES(?,?,?)",
                    (item.kind, item.id, clean_name(name)),
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO sources VALUES(?,?,?)",
                    (scan_key(source), item.kind, item.id),
                )

    def items(self, source):
        rows = self.db.execute(
            """SELECT kind,id,name FROM sources JOIN media USING(kind,id)
                                  WHERE source=? ORDER BY sources.rowid""",
            (scan_key(source),),
        )
        return [(Media(kind, mid), name) for kind, mid, name in rows]

    def done(self, item):
        row = self.db.execute(
            "SELECT filename, size FROM media WHERE kind=? AND id=?",
            (item.kind, item.id),
        ).fetchone()
        if not row or not row[0] or Path(row[0]).name != row[0]:
            return False
        path = self.output / row[0]
        return path.is_file() and path.stat().st_size == row[1] > 0

    def finish(self, item, path):
        with self.db:
            self.db.execute(
                "UPDATE media SET filename=?,size=? WHERE kind=? AND id=?",
                (path.name, path.stat().st_size, item.kind, item.id),
            )

    def close(self):
        self.db.close()
