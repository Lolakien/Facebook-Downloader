"""Exercise task recovery using synthetic media in independent temporary directories."""

import asyncio
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from facebook_downloader.browser import StopRun
from facebook_downloader.gui_worker import execute
from facebook_downloader.history import History
from facebook_downloader.inputs import parse_target
from facebook_downloader.model import Media
from facebook_downloader.recovery import (
    BOTH,
    RESUME,
    SCAN,
    Job,
    RecoveryError,
    RecoveryStore,
)


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch("facebook_downloader.runlog.RUNS", tmp / "runs"))
        self.root = tmp / "downloads"
        self.store = RecoveryStore(tmp / "app" / "recovery.sqlite3")
        self.tab = Media("photos", "demo")
        self.items = [Media("photo", str(i)) for i in range(1, 6)]
        self.context = Mock(cookies=AsyncMock(return_value=[]))

    def test_scan_only_no_registry(self):
        self.store.register(Job(self.tab, self.root, SCAN, None))
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.store.list_tasks(), [])

    def test_save_only_canonical_tab_and_discard_one_entry(self):
        src = parse_target("https://www.facebook.com/Demo/photos?ref=private-token")
        first = self.store.register(Job(src, self.root, BOTH, 5))
        other = self.store.register(
            Job(Media("reels_tab", "123"), self.root, RESUME, None)
        )
        self.assertEqual([r.job for r in self.store.list_tasks()], [other, first])
        self.assertNotIn(b"private-token", self.store.path.read_bytes())
        with closing(History(self.root)) as history:
            history.add(src, "Demo", self.items)
            saved = history.destination(src) / "test.jpg"
            saved.write_bytes(b"keep")
            history.finish(src, self.items[0], saved)
        before = (saved.parent / "history.sqlite3").read_bytes()
        first.ticket.discard()
        self.assertEqual(saved.read_bytes(), b"keep")
        self.assertEqual((saved.parent / "history.sqlite3").read_bytes(), before)
        self.assertEqual([r.job for r in self.store.list_tasks()], [other])

    async def test_limited_resume_after_interruption_never_expands_selection(self):
        with closing(History(self.root)) as history:
            history.add(self.tab, "Demo", self.items)
        job = self.store.register(Job(self.tab, self.root, RESUME, 3))
        requests = []

        async def photo(ctx, item, name, folder):
            requests.append(item.id)
            if len(requests) == 2:
                raise asyncio.CancelledError
            path = folder / f"Demo-3x3-{item.id}.jpg"
            path.write_bytes(b"sample")
            return path

        with (
            patch("facebook_downloader.queue.photo", photo),
            patch("facebook_downloader.gui_worker.collect") as scan,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await execute(self.context, job)
            (saved,) = RecoveryStore(self.store.path).list_tasks()
            self.assertEqual((saved.completed, saved.total), (1, 3))
            self.assertEqual(await execute(self.context, saved.job), "Finished")
            scan.assert_not_awaited()
        self.assertEqual(requests, ["1", "2", "2", "3"])
        self.assertEqual(self.store.list_tasks(), [])
        with closing(History(self.root)) as history:
            self.assertEqual([m for m, _ in history.pending(self.tab)], self.items[3:])

    async def test_scan_interrupted_restarts_original_limit(self):
        job = self.store.register(Job(self.tab, self.root, BOTH, 2))
        with (
            patch(
                "facebook_downloader.gui_worker.collect",
                side_effect=asyncio.CancelledError,
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            await execute(self.context, job)
        (saved,) = self.store.list_tasks()
        self.assertIsNone(saved.total)

        async def scan(ctx, source, history, limit, name):
            self.assertEqual((source, limit), (self.tab, 2))
            history.add(source, "Demo", self.items[:2])
            return [(m, "Demo") for m in self.items[:2]], "limit"

        with (
            patch("facebook_downloader.gui_worker.collect", scan),
            patch("facebook_downloader.queue.photo", side_effect=StopRun("HTTP 429")),
            self.assertRaises(StopRun),
        ):
            await execute(self.context, saved.job)
        (saved,) = self.store.list_tasks()
        self.assertEqual(saved.job.ticket.selection(saved.job), self.items[:2])

    async def test_reel_rechecks_actual_history_not_display_counter(self):
        tab = Media("reels_tab", "123")
        job = self.store.register(Job(tab, self.root, BOTH, 2))
        a, b = Media("reel", "77"), Media("reel", "88")
        with closing(History(self.root)) as history:
            history.add(tab, "Demo", [a, b])
            for item in (a, b):
                path = history.destination(tab) / f"Demo-720p-{item.id}.mp4"
                path.write_bytes(b"reel")
                history.finish(tab, item, path)
            path.write_bytes(b"bad!")
        job.ticket.pin([(b, "Demo"), (a, "Demo")])
        with job.ticket.track([a, b]):
            pass
        with (
            patch("facebook_downloader.gui_worker.check_dependencies"),
            patch(
                "facebook_downloader.gui_worker.download", return_value=1
            ) as transfer,
        ):
            self.assertIn("errors", await execute(self.context, job))
            self.assertEqual(transfer.await_args.args[2], [(b, "Demo")])
            self.assertEqual(transfer.await_args.kwargs["skipped"], [a])
        self.assertEqual(self.store.list_tasks()[0].completed, 1)

    async def test_missing_disk_or_history_does_not_create_new_output(self):
        job = self.store.register(Job(self.tab, self.root, BOTH, None))
        job.ticket.pin([(self.items[0], "Demo")])
        with self.assertRaisesRegex(RecoveryError, "History unavailable"):
            await execute(self.context, job)
        self.assertFalse(self.root.exists())
        self.assertEqual(len(self.store.list_tasks()), 1)

    async def test_invalid_saved_selection_fails_closed(self):
        job = self.store.register(Job(self.tab, self.root, BOTH, 1))
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("""UPDATE tasks SET selection='["not-an-id"]',total=1""")
        with patch("facebook_downloader.gui_worker.download") as download:
            with self.assertRaises(RecoveryError):
                await execute(self.context, job)
            download.assert_not_awaited()

    async def test_checkpoint_survives_hard_process_exit(self):
        script = """
import os, sys
from pathlib import Path
from facebook_downloader.model import Media
from facebook_downloader.recovery import BOTH, Job, RecoveryStore
store = RecoveryStore(Path(sys.argv[1]))
job = store.register(Job(Media("photos","demo"),Path(sys.argv[2]),BOTH,None))
job.ticket.pin([(Media("photo","91"),"Demo")])
os._exit(13)
"""
        child = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", script, str(self.store.path), str(self.root)],
            capture_output=True,
            timeout=25,
        )
        self.assertEqual(child.returncode, 13, child.stderr)
        (task,) = self.store.list_tasks()
        self.assertEqual(task.job.ticket.selection(task.job), [Media("photo", "91")])
