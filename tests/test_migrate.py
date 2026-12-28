"""Test the one-time migration on a temporary legacy download library."""

import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from facebook_downloader.history import History
from facebook_downloader.migrate import main, plan, read_locations, relocate
from facebook_downloader.model import Media, target_url


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.legacy = self.root / "history.sqlite3"
        with closing(sqlite3.connect(self.legacy)) as db, db:
            db.executescript("""
              CREATE TABLE media(kind TEXT,id TEXT,name TEXT,filename TEXT,size INTEGER,
                PRIMARY KEY(kind,id));
              CREATE TABLE sources(source TEXT,kind TEXT,id TEXT);
            """)

    def seed(self, item, source, filename):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")
        with closing(sqlite3.connect(self.legacy)) as db, db:
            db.execute(
                "INSERT INTO media VALUES(?,?,?,?,?)",
                (item.kind, item.id, "Demo", filename, 5),
            )
            url = target_url(source)
            key = "grid-v1:" + url if source.kind in {"reels_tab", "photos"} else url
            db.execute("INSERT INTO sources VALUES(?,?,?)", (key, item.kind, item.id))
        return path

    def run_tool(self, apply=False):
        out = io.StringIO()
        with redirect_stdout(out):
            status = main(["--output", str(self.root)] + (["--apply"] if apply else []))
        return status, out.getvalue()

    def test_preview_then_apply_all_four_folders_and_repeat(self):
        cases = [
            (Media("reel", "11"), Media("reel", "11"), "A-1080p-11.mp4", "Reels"),
            (Media("photo", "12"), Media("photo", "12"), "A-1x1-12.jpg", "Photos"),
            (
                Media("reel", "13"),
                Media("reels_tab", "100"),
                "A-1080p-13.mp4",
                "Profile_100/Reels",
            ),
            (
                Media("photo", "14"),
                Media("photos", "200"),
                "A-1x1-14.jpg",
                "Profile_200/Photos",
            ),
        ]
        for item, source, filename, _ in cases:
            self.seed(item, source, filename)
        existing = self.seed(
            Media("photo", "15"),
            Media("photos", "200"),
            "Profile_200/Photos/A-1x1-15.jpg",
        )
        old = self.legacy.read_bytes()
        before = {
            p.relative_to(self.root).as_posix(): p.read_bytes()
            for p in self.root.rglob("*")
            if p.is_file()
        }
        status, log = self.run_tool()
        self.assertEqual(status, 0)
        self.assertIn("Planned=4 Held=0", log)
        self.assertEqual(
            before,
            {
                p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in self.root.rglob("*")
                if p.is_file()
            },
        )
        status, log = self.run_tool(True)
        self.assertEqual(status, 0)
        self.assertIn("Moved=4 Held=0 Verified=4", log)
        self.assertEqual(existing.read_bytes(), b"media")
        self.assertEqual(self.legacy.read_bytes(), old)
        with closing(History(self.root)) as h:
            for item, source, filename, folder in cases:
                self.assertFalse((self.root / filename).exists())
                self.assertEqual((self.root / folder / filename).read_bytes(), b"media")
                self.assertTrue(h.done(source, item))
                self.assertEqual(h.prepare(source, item, "Demo"), "skipped")
                with closing(
                    sqlite3.connect(self.root / folder / "history.sqlite3")
                ) as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT filename,status FROM media WHERE id=?", (item.id,)
                        ).fetchone(),
                        (folder + "/" + filename, "Completed"),
                    )
        self.assertIn("Moved=0 Held=0 Verified=0", self.run_tool(True)[1])

    def test_hold_unknown_ambiguous_collision_and_bad_size(self):
        collision = self.seed(Media("photo", "1"), Media("photo", "1"), "A-1x1-1.jpg")
        dest = self.root / "Photos" / collision.name
        dest.parent.mkdir()
        dest.write_bytes(b"other")
        corrupt = self.seed(Media("photo", "2"), Media("photo", "2"), "A-1x1-2.jpg")
        corrupt.write_bytes(b"bad")
        ambiguous = self.seed(
            Media("photo", "3"), Media("photos", "100"), "A-1x1-3.jpg"
        )
        with closing(sqlite3.connect(self.legacy)) as db, db:
            db.execute(
                "INSERT INTO sources VALUES(?,'photo','3')",
                (target_url(Media("photos", "200")),),
            )
        unknown = self.root / "unknown.mp4"
        unknown.write_bytes(b"unknown")
        valid = self.seed(Media("reel", "4"), Media("reel", "4"), "A-1080p-4.mp4")
        self.assertIn("Planned=1 Held=4", self.run_tool()[1])
        status, log = self.run_tool(True)
        self.assertEqual(status, 1)
        self.assertIn("Moved=1 Held=4 Verified=1", log)
        self.assertFalse(valid.exists())
        self.assertEqual(dest.read_bytes(), b"other")
        for path in (collision, corrupt, ambiguous, unknown):
            self.assertTrue(path.exists())

    def test_recovery_with_disk_move_done_but_history_not_committed(self):
        item = Media("reel", "11")
        src = self.seed(item, item, "A-1080p-11.mp4")
        with closing(History(self.root)) as h:
            rows, reasons = read_locations(self.root)
            moves, held = plan(self.root, rows, reasons)
            self.assertFalse(held)
            with (
                patch.object(h, "_record", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                relocate(h, moves[0])
        self.assertFalse(src.exists())
        with closing(History(self.root)) as h:
            self.assertTrue(h.done(item, item))
            self.assertEqual(
                h.db.execute("SELECT COUNT(*) FROM relocations").fetchone()[0], 0
            )
            self.assertTrue((self.root / "Reels" / src.name).exists())
        self.assertEqual(self.run_tool(True)[0], 0)

    def test_already_initialized_global_index(self):
        item = Media("photo", "12")
        src = self.seed(item, item, "A-1x1-12.jpg")
        with closing(History(self.root)) as h:
            self.assertTrue(h.done(item, item))
        status, log = self.run_tool()
        self.assertEqual(status, 0)
        self.assertIn("Planned=1 Held=0", log)
        self.assertTrue(src.exists())
        self.assertEqual(self.run_tool(True)[0], 0)
        self.assertFalse(src.exists())
