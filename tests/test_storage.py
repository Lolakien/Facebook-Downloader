"""Exercise actual folder databases and file moves without Facebook traffic."""

import io
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager, closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from facebook_downloader.cli import run
from facebook_downloader.history import History
from facebook_downloader.model import Media


def local_row(folder, mid):
    with closing(sqlite3.connect(folder / "history.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        return db.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()


class StorageRules(unittest.IsolatedAsyncioTestCase):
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

    def seed(self, item, filename):
        self.h.add(item, "Single", [item])
        path = self.h.destination(item) / filename
        path.write_bytes(b"media")
        self.h.finish(item, item, path)
        return path

    def test_promote_skip_rebuild_and_resume(self):
        for item, source, folder, quality, ext in (
            (Media("reel", "515"), Media("reels_tab", "100"), "Reels", "1080p", "mkv"),
            (self.item, self.profile, "Photos", "843x1500", "jpg"),
        ):
            single = self.seed(item, f"Demo-{quality}-515.{ext}")
            self.assertEqual(single.parent, self.root / folder)
            self.assertEqual(self.h.prepare(item, item, None), "skipped")
            self.h.add(source, "New: Name", [item])
            self.assertFalse(self.h.done(source, item))
            self.assertEqual(self.h.prepare(source, item, "New: Name"), "moved")
            self.assertFalse(single.exists())
            dest = self.root / "Profile_100" / folder / f"New_ Name-{quality}-515.{ext}"
            self.assertEqual(dest.read_bytes(), b"media")
            self.assertEqual(self.h.prepare(source, item, "New"), "skipped")
            self.assertEqual(self.h.prepare(item, item, None), "skipped")
            moved = local_row(single.parent, "515")
            complete = local_row(dest.parent, "515")
            self.assertEqual(moved["status"], "Moved")
            self.assertEqual(moved["moved_to"], complete["filename"])
            self.assertEqual(complete["status"], "Completed")
            self.assertEqual(complete["original_url"], item.url)
            self.assertEqual(complete["quality"], quality)
            self.assertEqual(complete["downloaded_at"], moved["downloaded_at"])
            self.assertEqual(complete["size"], 5)
            self.assertEqual(
                self.h.prepare(Media(source.kind, "200"), item, "Other"), "download"
            )
        self.h.close()
        (self.root / "global_index.sqlite3").unlink()
        self.open_history()
        self.assertTrue(self.h.done(self.item, self.item))
        self.assertTrue(self.h.done(self.profile, self.item))
        self.assertEqual(
            self.h.db.execute("SELECT COUNT(*) FROM locations").fetchone()[0], 2
        )
        dest.unlink()
        self.assertFalse(self.h.done(self.item, self.item))
        self.assertFalse(self.h.done(self.profile, self.item))
        self.assertTrue(self.h.done(Media("reel", "515"), Media("reel", "515")))

    def test_collision_does_not_touch_files(self):
        single = self.seed(self.item, "Old-1x1-515.jpg")
        self.h.add(self.profile, "Demo", [self.item])
        dest = self.h.destination(self.profile) / "Demo-1x1-515.jpg"
        dest.write_bytes(b"other")
        with self.assertRaises(FileExistsError):
            self.h.prepare(self.profile, self.item, "Demo")
        self.assertEqual(single.read_bytes(), b"media")
        self.assertEqual(dest.read_bytes(), b"other")
        self.assertFalse(self.h.done(self.profile, self.item))
        self.assertTrue(self.h.done(self.item, self.item))

    def test_no_move_if_source_incomplete(self):
        single = self.seed(self.item, "Old-1x1-515.jpg")
        single.write_bytes(b"x")
        self.h.add(self.profile, "Demo", [self.item])
        self.assertEqual(self.h.prepare(self.profile, self.item, "Demo"), "download")
        self.assertTrue(single.exists())

    def test_recover_after_interrupt_before_database_commit(self):
        single = self.seed(self.item, "Old-1x1-515.jpg")
        self.h.add(self.profile, "Demo", [self.item])
        with (
            patch.object(self.h, "_record", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.h.prepare(self.profile, self.item, "Demo")
        self.h.close()
        self.open_history()
        self.assertFalse(single.exists())
        self.assertTrue(self.h.done(self.profile, self.item))
        self.assertEqual(local_row(single.parent, "515")["status"], "Moved")
        self.assertEqual(
            self.h.db.execute("SELECT COUNT(*) FROM moves").fetchone()[0], 0
        )

    async def test_scan_only_then_resume_then_profile_b_and_single(self):
        item = self.item
        first = self.profile
        second = Media("photos", "200")
        args = SimpleNamespace(name=None, limit=None, scan_only=False, resume=False)

        @asynccontextmanager
        async def browser():
            yield object()

        async def fake_scan(ctx, source, history, limit, name):
            name = "Name" + source.id
            history.add(source, name, [item])
            return [(item, name)], "grid-end"

        async def fake_photo(ctx, item, name, output):
            file = output / f"{name}-1x1-515.jpg"
            file.write_bytes(b"same")
            return file

        log = io.StringIO()
        with (
            redirect_stdout(log),
            patch("facebook_downloader.cli.session", browser),
            patch("facebook_downloader.cli.login"),
            patch("facebook_downloader.cli.collect", side_effect=fake_scan),
            patch("facebook_downloader.queue.photo", side_effect=fake_photo) as worker,
        ):
            self.assertEqual(await run(args, [item], self.h), 0)
            args.scan_only = True
            self.assertEqual(await run(args, [first, second], self.h), 0)
            self.assertTrue((self.root / "Photos/Name515-1x1-515.jpg").exists())
            args.scan_only = False
            args.resume = True
            self.assertEqual(await run(args, [first, second], self.h), 0)
            self.assertIn(
                "Selected=2 Saved=1 Moved=1 Skipped=0 Errors=0", log.getvalue()
            )
            args.resume = False
            self.assertEqual(await run(args, [item, first, second], self.h), 0)
            self.assertIn(
                "Selected=3 Saved=0 Moved=0 Skipped=3 Errors=0", log.getvalue()
            )
            self.assertEqual(worker.await_count, 2)
            self.assertEqual(len(list(self.root.glob("Profile_*/Photos/*.jpg"))), 2)
            self.assertEqual(
                [
                    r[0]
                    for r in self.h.db.execute(
                        "SELECT profile FROM locations ORDER BY profile"
                    )
                ],
                ["100", "200"],
            )

    def test_missing_single_history_never_moves_source(self):
        path = self.seed(self.item, "Demo-1x1-515.jpg")
        self.h.add(self.profile, "Demo", [self.item])
        (path.parent / "history.sqlite3").unlink()
        with self.assertRaisesRegex(ValueError, "Cannot confirm Single history"):
            self.h.prepare(self.profile, self.item, "Demo")
        self.assertEqual(path.read_bytes(), b"media")
        self.assertFalse(self.h.done(self.profile, self.item))

    def test_equal_bytes_different_ids_are_independent(self):
        path = self.seed(self.item, "Demo-1x1-515.jpg")
        other = Media("photo", "516")
        self.h.add(other, "Other", [other])
        self.assertEqual(self.h.prepare(other, other, None), "download")
        second = self.seed(other, "Demo-1x1-516.jpg")
        self.assertEqual(path.read_bytes(), second.read_bytes())
        self.assertEqual(self.h.items(self.item), [(self.item, "Single")])
        self.assertTrue(self.h.done(other, other))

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

    def test_single_resume_after_promotion(self):
        self.seed(self.item, "Demo-1x1-515.jpg")
        self.h.add(self.profile, "Demo", [self.item])
        self.assertEqual(self.h.pending(self.profile), [(self.item, "Demo")])
        self.assertEqual(self.h.prepare(self.profile, self.item, "Demo"), "moved")
        self.assertEqual(self.h.pending(self.item), [])
        self.assertEqual(self.h.pending(self.profile), [])

    def test_reject_flat_file(self):
        self.h.add(self.item, "Demo", [self.item])
        path = self.root / "Demo-1x1-515.jpg"
        path.write_bytes(b"test")
        with self.assertRaises(OSError):
            self.h.finish(self.item, self.item, path)
        self.assertEqual(path.read_bytes(), b"test")
