"""Worker lifetime tests. No desktop, credentials, or platform traffic."""
import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from queue import Empty
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock, Mock, patch

from facebook_downloader import gui_worker as gui
from facebook_downloader.browser import StopRun
from facebook_downloader.history import History
from facebook_downloader.model import Media


class WorkerLifetime(unittest.TestCase):
    def setUp(self):
        self.closed = Event()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.root / "runs"))
        self.context = Mock(cookies=AsyncMock(return_value=[]))

        @asynccontextmanager
        async def session():
            try:
                yield self.context
            finally:
                self.closed.set()

        self.enterContext(patch.object(gui, "session", session))
        self.login = self.enterContext(patch.object(gui, "login"))
        self.job = gui.Job(Media("photos", "123"), self.root, gui.SCAN, None)
        self.worker = gui.Worker(self.job)
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.worker.shutdown()
        if self.worker.ident is not None:
            self.worker.join(4)
            self.assertFalse(self.worker.is_alive())

    def wait(self, key):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            try:
                event, args = self.worker.events.get(timeout=0.1)
            except Empty:
                if not self.worker.is_alive():
                    self.fail(self.worker.message)
                continue
            if event == key:
                return args
        self.fail(f"Missing event: {key}")

    def test_stop_scan_then_submit_uses_same_session(self):
        started = Event()
        cleaned = Event()

        async def collect(*args):
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                cleaned.set()

        with patch.object(gui, "collect", collect):
            self.worker.start()
            self.assertTrue(started.wait(3))
            self.worker.stop()
            self.assertEqual(self.wait("done"), ("Stopped",))
        self.assertTrue(cleaned.is_set())
        self.assertFalse(self.closed.is_set())
        with patch.object(gui, "execute", return_value="Finished") as execute:
            self.worker.submit(self.job)
            self.assertEqual(self.wait("done"), ("Finished",))
            execute.assert_awaited_once_with(self.context, self.job)
        self.login.assert_awaited_once()
        self.shutdown()
        self.assertTrue(self.closed.is_set())

    def test_cancel_queued_job_does_not_interrupt_login(self):
        signing = Event()
        ready = Event()

        async def login(context):
            signing.set()
            while not ready.is_set():
                await asyncio.sleep(0.01)

        self.login.side_effect = login
        with patch.object(gui, "execute", return_value="Finished") as execute:
            self.worker.start()
            self.assertTrue(signing.wait(3))
            self.worker.stop()
            self.assertEqual(self.wait("done"), ("Stopped",))
            ready.set()
            self.wait("online")
            self.worker.submit(self.job)
            self.assertEqual(self.wait("done"), ("Finished",))
            execute.assert_awaited_once()
        self.assertFalse(self.closed.is_set())

    def test_shutdown_during_login(self):
        signing = Event()

        async def login(context):
            signing.set()
            await asyncio.sleep(60)

        self.login.side_effect = login
        self.worker.start()
        self.assertTrue(signing.wait(3))
        self.shutdown()
        self.assertTrue(self.closed.is_set())

    def test_access_problem_disables_work_until_logout(self):
        with patch.object(gui, "execute", side_effect=StopRun("HTTP 429")) as execute:
            self.worker.start()
            self.assertEqual(self.wait("blocked"), ("HTTP 429",))
            self.worker.submit(self.job)
            self.assertTrue(self.worker.blocked)
            self.assertFalse(self.closed.is_set())
            self.shutdown()
            self.assertTrue(self.closed.is_set())
            execute.assert_awaited_once()

    def test_cancel_reel_waits_for_transfer_and_keeps_history(self):
        item, other = Media("reel", "5"), Media("reel", "6")
        source = Media("reels_tab", "123")
        job = self.worker.first = gui.Job(source, self.root, gui.RESUME, None)
        history = History(self.root)
        history.add(source, "Demo", [item, other])
        history.close()
        started, finished = Event(), Event()

        def transfer(current, name, output, cookies, stop):
            started.set()
            if not stop.wait(3):
                raise AssertionError("Transfer was not signalled")
            # A file already published at cancellation must not be orphaned.
            path = output / "Demo-720p-5.mp4"
            path.write_bytes(b"video")
            finished.set()
            return path

        with patch.object(gui, "check_dependencies"), patch(
            "facebook_downloader.queue.reel", side_effect=transfer
        ) as reel:
            self.worker.start()
            self.assertTrue(started.wait(3))
            self.worker.stop()
            self.assertEqual(self.wait("done"), ("Stopped",))
            self.assertTrue(finished.is_set())
            reel.assert_called_once()
        self.assertFalse(self.closed.is_set())
        history = History(self.root)
        self.addCleanup(history.close)
        self.assertTrue(history.done(job.source, item))
        self.assertFalse(history.done(job.source, other))

    def test_logout_during_scan_waits_for_cleanup(self):
        started, cleaned = Event(), Event()

        async def scan(*args):
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.01)
                if not self.closed.is_set():
                    cleaned.set()

        with patch.object(gui, "collect", scan):
            self.worker.start()
            self.assertTrue(started.wait(3))
            self.worker.stop()
            self.shutdown()
        self.assertTrue(cleaned.is_set())
        self.assertTrue(self.closed.is_set())

    def test_stop_photo_does_not_close_login(self):
        started = Event()

        async def photo(*args):
            started.set()
            await asyncio.sleep(60)

        source = self.job.source
        history = History(self.root)
        history.add(source, "Demo", [Media("photo", "9")])
        history.close()
        self.worker.first = gui.Job(source, self.root, gui.RESUME, None)
        with patch("facebook_downloader.queue.photo", photo):
            self.worker.start()
            self.assertTrue(started.wait(3))
            self.worker.stop()
            self.assertEqual(self.wait("done"), ("Stopped",))
        self.assertFalse(self.closed.is_set())
        self.login.assert_awaited_once()

    def test_missing_ffmpeg_only_fails_one_job(self):
        self.worker.first = gui.Job(Media("reels_tab", "3"), self.root, gui.BOTH, 1)
        with patch("facebook_downloader.media.shutil.which", return_value=None):
            self.worker.start()
            self.assertIn("ffmpeg", self.wait("done")[0])
        self.assertFalse(self.worker.blocked)
        self.assertFalse(self.closed.is_set())
        with patch.object(gui, "execute", return_value="Photo scan") as execute:
            self.worker.submit(self.job)
            self.assertEqual(self.wait("done"), ("Photo scan",))
            execute.assert_awaited_once()

    def test_pause_continue_and_cancel_at_boundary(self):
        async def execute(*args):
            self.worker.paused.set()
            await gui.checkpoint()
            return "Finished"

        with patch.object(gui, "execute", execute):
            self.worker.start()
            self.assertEqual(self.wait("paused"), (True,))
            self.worker.paused.clear()
            self.assertEqual(self.wait("done"), ("Finished",))
            self.worker.submit(self.job)
            self.assertEqual(self.wait("paused"), (True,))
            self.worker.stop()
            self.assertEqual(self.wait("done"), ("Stopped",))
            self.assertFalse(self.closed.is_set())
