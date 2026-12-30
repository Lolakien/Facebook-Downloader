"""Exercise actual folder databases and compatibility without Facebook traffic."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from facebook_downloader.history import History
from facebook_downloader.model import Media


class StorageRules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.open_history()
        self.item = Media("photo", "515")
        self.profile = Media("photos", "100")

    def open_history(self):
        self.h = History(self.root)
        self.addCleanup(self.h.close)

    def test_completed_path_checks_file_with_one_lookup(self):
        h, source, item = self.h, self.profile, self.item
        self.assertIsNone(h.completed_path(source, item))
        h.add(source, "Demo", [item])
        path = h.destination(source) / "Demo-1x1-515.jpg"
        path.write_bytes(b"image")
        h.finish(source, item, path)
        queries = []
        h.db.set_trace_callback(queries.append)
        self.assertEqual(h.completed_path(source, item), path)
        self.assertEqual(len([q for q in queries if "SELECT" in q.upper()]), 1)
        path.write_bytes(b"x")
        self.assertIsNone(h.completed_path(source, item))
        path.unlink()
        self.assertIsNone(h.completed_path(source, item))

    def test_pending_order_limit_and_size(self):
        items = [Media("photo", str(i)) for i in (4, 3, 2, 1)]
        with self.assertRaisesRegex(ValueError, "No saved scan"):
            self.h.pending(self.profile)
        self.h.add(self.profile, "Demo", items)
        for item in items[:3]:
            path = self.h.destination(self.profile) / f"Demo-1x1-{item.id}.jpg"
            path.write_bytes(b"test")
            self.h.finish(self.profile, item, path)
        path.unlink()
        (path.parent / "Demo-1x1-3.jpg").write_bytes(b"x")
        queries = []
        self.h.db.set_trace_callback(queries.append)
        self.assertEqual(
            self.h.pending(self.profile, 2), [(i, "Demo") for i in items[1:3]]
        )
        self.assertEqual(len([q for q in queries if "SELECT" in q.upper()]), 1)
        self.assertEqual(self.h.pending(self.profile), [(i, "Demo") for i in items[1:]])

    def test_existing_folder_history_is_authoritative(self):
        folder = self.h.destination(self.profile)
        path = folder / "Demo-1x1-515.jpg"
        path.write_bytes(b"image")
        with closing(sqlite3.connect(folder / "history.sqlite3")) as db, db:
            db.execute("""CREATE TABLE media(kind TEXT,id TEXT,name TEXT,original_url TEXT,
                filename TEXT,quality TEXT,size INTEGER,downloaded_at TEXT,status TEXT,
                moved_to TEXT,PRIMARY KEY(kind,id))""")
            db.execute(
                "INSERT INTO media VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                (
                    "photo",
                    "515",
                    "Demo",
                    self.item.url,
                    path.relative_to(self.root).as_posix(),
                    "1x1",
                    5,
                    "2026-12-28",
                    "Completed",
                ),
            )
        old_files = [
            "global_index.sqlite3",
            "history.sqlite3",
            "Photos/history.sqlite3",
            "Photos/Demo-1x1-515.jpg",
        ]
        for filename in old_files:
            file = self.root / filename
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b"untouched")
        self.h.add(self.profile, "Demo", [self.item])
        self.assertEqual(self.h.pending(self.profile), [])
        path.unlink()
        self.assertEqual(self.h.pending(self.profile), [(self.item, "Demo")])
        for filename in old_files:
            self.assertEqual((self.root / filename).read_bytes(), b"untouched")

    def test_tab_isolation_and_equal_content(self):
        for tab, kind in (("photos", "photo"), ("reels_tab", "reel")):
            source = Media(tab, "100")
            items = [Media(kind, str(i)) for i in (515, 516)]
            self.h.add(source, "Demo", items)
            for item in items:
                self.assertFalse(self.h.done(source, item))
                path = self.h.destination(source) / item.id
                path.write_bytes(b"same")
                self.h.finish(source, item, path)
            self.assertEqual(self.h.pending(source), [])
        self.assertEqual(self.h.pending(self.profile), [])

    def test_reject_single_destination(self):
        with self.assertRaises(ValueError):
            self.h.destination(self.item)
        self.assertFalse((self.root / "Photos").exists())

    def test_reject_flat_file(self):
        self.h.add(self.profile, "Demo", [self.item])
        path = self.root / "Demo-1x1-515.jpg"
        path.write_bytes(b"test")
        with self.assertRaises(OSError):
            self.h.finish(self.profile, self.item, path)
        self.assertEqual(path.read_bytes(), b"test")
