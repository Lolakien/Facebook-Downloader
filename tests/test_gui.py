"""Offline desktop smoke tests. Never contact Facebook or write to user settings."""

import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if not find_spec("PySide6"):
    raise unittest.SkipTest("Install the gui extra for desktop tests")

from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from facebook_downloader import gui
from facebook_downloader import gui_style as style
from facebook_downloader import gui_worker as worker
from facebook_downloader.events import report
from facebook_downloader.model import Media

URL = "https://www.facebook.com/profile.php?id=123&sk=photos"


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.root / "runs"))
        settings = QSettings(str(self.root / "test.ini"), QSettings.IniFormat)
        with (
            patch.object(gui, "QSettings", return_value=settings),
            patch.object(
                gui, "recovery_path", return_value=self.root / "recovery.sqlite3"
            ),
            patch.object(gui, "wallpaper", return_value=self.root / "x"),
        ):
            self.w = gui.Window()
        self.w.location.setText(str(self.root))
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.wait(lambda: self.w.worker is None)
        self.app.processEvents()

    def wait(self, condition):
        for _ in range(1500):
            self.app.processEvents()
            if condition():
                return
            QTest.qWait(10)
        self.fail(self.w.status.text())

    def test_input(self):
        for url in [
            "https://www.facebook.com/reel/12",
            "https://www.facebook.com/photo.php?fbid=1",
            URL + " " + URL,
            "https://example.com/user/photos",
        ]:
            self.w.url.setText(url)
            self.assertFalse(self.w.start.isEnabled())
        for url, folder in [
            (URL, "Profile_123/Photos"),
            ("https://www.facebook.com/Demo/reels/", "Profile_demo/Reels"),
        ]:
            self.w.url.setText(url)
            self.assertTrue(self.w.start.isEnabled())
            self.assertEqual(self.w.folder.text(), str(Path(folder)))
            self.assertEqual(self.w.selection().mode, worker.BOTH)
            self.assertFalse((self.root / folder).exists())

    def test_large_list(self):
        items = [Media("photo", str(i)) for i in range(5000)]
        self.w.model.add(items)
        self.w.model.update(items[-1], "Failed", "Timeout")
        self.w.filter("Failed")
        self.assertEqual(self.w.table.proxy.rowCount(), 1)
        self.w.filter("All")
        self.assertEqual(self.w.table.proxy.rowCount(), 5000)
        self.w.reset()
        self.assertEqual(self.w.table.proxy.rowCount(), 0)

    def test_wallpaper(self):
        file = self.root / "pic.png"
        target = self.root / "background" / "wallpaper.img"
        with (
            patch.object(style, "wallpaper", return_value=target),
            patch.object(
                style.QFileDialog, "getOpenFileName", return_value=(str(file), "")
            ),
        ):
            dlg = style.Appearance(self.w)
            for color in ["red", "green"]:
                Image.new("RGB", (14, 30), color).save(file)
                dlg.choose()
                self.assertEqual(file.read_bytes(), target.read_bytes())
                file.unlink()
                self.assertEqual(len(list(target.parent.iterdir())), 1)
                self.w.paint_wall()
            before = target.read_bytes()
            file.write_bytes(b"bad")
            with self.assertRaises(OSError):
                style.replace_image(file, target)
            self.assertEqual(target.read_bytes(), before)
            dlg.controls["mode"].setCurrentText("Solid Color")
            self.assertTrue(target.exists())
            dlg.reset()
            self.assertFalse(target.exists())

    def test_session_scan_download_skip_resume_and_logout(self):
        from unittest.mock import Mock

        @asynccontextmanager
        async def session():
            yield Mock()

        async def collect(ctx, source, history, limit, name):
            item = Media("photo", "7")
            history.add(source, "Demo", [item])
            report("found", [item])
            return [(item, "Demo")], "grid-end"

        async def photo(ctx, item, name, output):
            file = output / "Demo-30x40-7.jpg"
            Image.new("RGB", (30, 40), "blue").save(file)
            return file

        w = self.w
        w.url.setText(URL)
        with (
            patch.object(worker, "session", session),
            patch.object(worker, "login") as login,
            patch.object(worker, "collect", collect),
            patch("facebook_downloader.queue.photo", photo),
        ):
            for index, expected in [
                (0, [1, 0, 0, 0]),
                (1, [1, 1, 0, 0]),
                (1, [1, 0, 1, 0]),
                (2, [0, 0, 0, 0]),
                (2, [1, 1, 0, 0]),
            ]:
                w.modes.buttons()[index].click()
                w.start.click()
                self.wait(lambda: not w.busy)
                self.assertEqual(
                    [int(m.text()) for m in w.metrics], expected, w.status.text()
                )
                if index != 2:
                    self.assertIn("coverage uncertain", w.status.text())
                if index == 0:
                    self.assertTrue(list(self.root.glob("*.txt")))
                if expected[0] == 0:
                    (self.root / "Profile_123/Photos/Demo-30x40-7.jpg").unlink()
            login.assert_awaited_once()
            w.login.click()
            self.wait(lambda: w.worker is None)
            self.assertFalse(w.online)

    def test_stop_during_login(self):
        import asyncio
        from unittest.mock import Mock

        @asynccontextmanager
        async def session():
            yield Mock()

        async def login(ctx):
            await asyncio.sleep(60)

        with (
            patch.object(worker, "session", session),
            patch.object(worker, "login", login),
        ):
            self.w.url.setText(URL)
            self.w.start.click()
            self.wait(lambda: self.w.worker.task is not None)
            thread = self.w.worker
            self.w.stop_button.click()
            self.wait(lambda: not self.w.busy)
            self.assertIs(self.w.worker, thread)
            self.assertEqual(self.w.login.text(), "Log out")
            self.w.login.click()
            self.wait(lambda: self.w.worker is None)
            self.assertFalse(self.w.online)

    def test_offline_chromium_scan_and_access_stop(self):
        from facebook_downloader.browser import session as browser_session
        from tests.test_browser import GRID_PAGE

        blocked = False

        @asynccontextmanager
        async def session():
            async with browser_session(
                headless=True, executable_path=os.getenv("TEST_CHROMIUM")
            ) as context:

                async def respond(route):
                    await route.fulfill(
                        status=429 if blocked else 200,
                        content_type="text/html",
                        body=GRID_PAGE,
                    )

                await context.route("**/*", respond)
                yield context

        w = self.w
        with patch.object(worker, "session", session), patch.object(worker, "login"):
            w.url.setText(URL)
            w.modes.buttons()[0].click()
            w.limit.setValue(1)
            w.start.click()
            self.wait(lambda: not w.busy)
            self.assertEqual(w.metrics[0].text(), "1", w.status.text())
            self.assertEqual(w.model.rows[0][1], "Scanned")
            blocked = True
            w.start.click()
            self.wait(lambda: not w.busy)
            self.assertTrue(w.worker.blocked)
            self.assertFalse(w.start.isEnabled())
            self.assertTrue(w.login.isEnabled())
            self.assertIn("429", w.status.text())
            w.login.click()
            self.wait(lambda: w.worker is None)
            self.assertFalse(w.online)

    def test_reels_all_serial_with_responsive_ui(self):
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest.mock import AsyncMock, Mock

        from PySide6.QtCore import QTimer
        from yt_dlp import YoutubeDL
        from yt_dlp.extractor.common import InfoExtractor

        @asynccontextmanager
        async def session():
            yield Mock(cookies=AsyncMock(return_value=[]))

        async def collect(ctx, source, history, limit, name):
            self.assertIsNone(limit)
            items = [Media("reel", str(i)) for i in range(101, 111)]
            history.add(source, "Demo", items)
            report("found", items)
            return [(item, "Demo") for item in items], "grid-end"

        clip = self.root / "fixture.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=90x160:d=0.4",
                "-c:v",
                "mpeg4",
                str(clip),
            ],
            check=True,
        )
        body = clip.read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        class FixtureIE(InfoExtractor):
            _VALID_URL = r"https://www\.facebook\.com/reel/(?P<id>\d+)"

            def _real_extract(self, url):
                return {
                    "id": self._match_id(url),
                    "title": "Test",
                    "url": f"http://127.0.0.1:{server.server_port}/media.mp4",
                    "ext": "mp4",
                }

        def local_ydl(opts):
            ydl = YoutubeDL(opts, auto_init=False)
            ydl.add_info_extractor(FixtureIE())
            return ydl

        with patch("facebook_downloader.media.YoutubeDL", local_ydl):
            w = self.w
            w.url.setText("https://www.facebook.com/demo/reels/")
            ticks = []
            timer = QTimer(w)
            timer.timeout.connect(lambda: ticks.append(w.counts["Completed"]))
            timer.start(20)
            with (
                patch.object(worker, "session", session),
                patch.object(worker, "login"),
                patch.object(worker, "collect", collect),
            ):
                w.start.click()
                self.assertFalse(w.table.timer.isActive())
                self.wait(lambda: not w.busy)
                self.assertTrue(w.table.timer.isActive())
                timer.stop()
                self.assertEqual(w.counts["Completed"], 10, w.status.text())
                self.assertEqual(len(list(self.root.rglob("Demo-*.mp4"))), 10)
                self.assertTrue(any(3 <= n < 10 for n in ticks), ticks)
                self.wait(lambda: any(w.model.cache.values()))
                w.login.click()
                self.wait(lambda: w.worker is None)

    def test_preview_cannot_block_ui_after_first_three(self):
        import threading

        from PySide6.QtCore import QTimer

        from facebook_downloader.gui_debug import snapshot

        release = threading.Event()
        entered = threading.Event()

        def slow(path):
            entered.set()
            release.wait(3)
            return b""

        w = self.w
        items = [Media("reel", str(i)) for i in range(6)]
        w.model.add(items)
        for item in items[:3]:
            w.model.update(item, "Completed", self.root / f"{item.id}.mp4")
        with patch("facebook_downloader.gui_list.thumbnail", slow):
            try:
                w.table.preview()
                self.wait(entered.is_set)
                QTimer.singleShot(10, lambda: w.filter("Completed"))
                self.wait(lambda: w.table.proxy.rowCount() == 3)
                self.assertFalse(w.table.future.done())
                self.assertIn("slow", snapshot("checking", "Downloading", 3))
            finally:
                release.set()

    def test_unique_counts_after_retry_and_repeated_events(self):
        w = self.w
        first, second = Media("photo", "1"), Media("photo", "2")
        w.model.add([first, first])
        w.model.add([first, second])
        for state in ["Downloading", "Retry", "Downloading", "Failed", "Failed"]:
            w.model.update(first, state)
        w.model.update(second, "Skipped", self.root / "image.png")
        w.model.update(Media("photo", "404"), "Failed")
        w.refresh()
        self.assertEqual([m.text() for m in w.metrics], ["2", "0", "1", "1"])
        self.assertEqual(w.model.processed, 2)
        self.assertFalse(w.model.active)
        self.assertEqual(w.bar.value(), 2)
        w.reset()
        self.assertFalse(w.counts)
        self.assertEqual(w.model.processed, 0)

    def test_stop_only_changes_active_rows(self):
        w = self.w
        items = [Media("photo", str(i)) for i in range(5)]
        w.model.add(items)
        for item, state in zip(
            items[:4], ["Downloading", "Retry", "Completed", "Failed"], strict=True
        ):
            w.model.update(item, state)
        w.phase = "Downloading"
        w.finish("Stopped")
        self.assertEqual(
            [row.state for row in w.model.rows],
            ["Stopped", "Stopped", "Completed", "Failed", "Pending"],
        )
        self.assertEqual(w.status.text(), "Stopped · Unprocessed 3")
        self.assertFalse(w.model.active)

    def test_progress_only_invalidates_progress_column(self):
        model = self.w.model
        item = Media("photo", "123")
        model.add([item])
        model.update(item, "Downloading")
        changes = []
        model.dataChanged.connect(
            lambda a, b, *_: changes.append((a.column(), b.column()))
        )
        model.update(item, "Downloading", None, "30%")
        model.update(item, "Downloading", None, "30%")
        self.assertEqual(changes, [(2, 2)])
        self.assertEqual(model.counts["Downloading"], 1)

    def test_logout_drains_final_result_without_reopening_controls(self):
        w = self.w
        item = Media("photo", "8")
        with patch.object(w, "worker", worker.Worker()) as thread:
            thread.shutdown()
            w.receive("found", ([item],))
            w.receive("item", (item, "Completed", self.root / "item.jpg"))
            w.receive("online", ())
            w.receive("done", ("Finished",))
            self.assertEqual(w.model.processed, 1)
            self.assertFalse(w.online)
            self.assertNotEqual(w.status.text(), "Finished")

    def test_exit_mid_transfer_and_reopen_later_resume_exact_batch(self):
        import asyncio
        from threading import Event
        from unittest.mock import Mock

        from PySide6.QtCore import QTimer

        started = Event()
        fetched = []
        items = [Media("photo", str(n)) for n in (21, 22, 23)]

        @asynccontextmanager
        async def session():
            yield Mock()

        async def collect(ctx, source, history, limit, name):
            history.add(source, "Demo", [Media("photo", "1"), *items])
            report("found", items)
            return [(item, "Demo") for item in items], "limit"

        async def photo(ctx, item, name, output):
            fetched.append(item.id)
            if len(fetched) == 2:
                started.set()
                await asyncio.sleep(60)
            file = output / f"Demo-30x40-{item.id}.jpg"
            Image.new("RGB", (30, 40), "blue").save(file)
            return file

        with (
            patch.object(worker, "session", session),
            patch.object(worker, "login") as login,
            patch.object(worker, "collect", side_effect=collect) as scan,
            patch("facebook_downloader.queue.photo", photo),
        ):
            w = self.w
            w.url.setText(URL)
            w.limit.setValue(3)
            w.start.click()
            self.wait(started.is_set)
            w.close()
            self.wait(lambda: w.worker is None)
            (saved,) = w.recovery.list_tasks()
            self.assertEqual((saved.completed, saved.total), (1, 3))
            with (
                patch.object(gui, "QSettings", return_value=w.settings),
                patch.object(gui, "wallpaper", return_value=self.root / "x"),
                patch.object(gui, "recovery_path", return_value=w.recovery.path),
            ):
                self.w = gui.Window()
            self.w.show()
            prompts = []

            def later():
                dialog = self.app.activeModalWidget()
                if dialog:
                    prompts.append(dialog.details.text())
                    dialog.reject()

            QTimer.singleShot(30, later)
            self.app.processEvents()
            self.assertTrue(prompts)
            self.assertIn("1 / 3", prompts[0])
            self.assertTrue(self.w.unfinished.isVisible())
            self.assertIsNone(self.w.worker)
            login.assert_awaited_once()
            QTimer.singleShot(30, lambda: self.app.activeModalWidget().resume.click())
            self.w.unfinished.click()
            self.wait(lambda: not self.w.busy)
            self.assertEqual(self.w.url.text(), URL)
            self.assertEqual(self.w.limit.value(), 3)
            self.assertEqual(self.w.selection().root, self.root)
            self.assertEqual(self.w.selection().mode, worker.RESUME)
            self.assertEqual(fetched, ["21", "22", "22", "23"])
            self.assertEqual(self.w.counts["Skipped"], 1)
            self.assertEqual(self.w.counts["Completed"], 2)
            self.assertEqual(self.w.recovery.list_tasks(), [])
            self.assertFalse(self.w.unfinished.isVisible())
            self.assertEqual(login.await_count, 2)
            scan.assert_awaited_once()

    def test_discard_confirmation_and_busy_lock(self):
        from PySide6.QtWidgets import QMessageBox

        from facebook_downloader.gui_recovery import lock_task

        store = self.w.recovery
        first = store.register(
            worker.Job(Media("photos", "5"), self.root, worker.BOTH, 3)
        )
        second = store.register(
            worker.Job(Media("reels_tab", "6"), self.root, worker.RESUME, None)
        )
        dialog = gui.RecoveryDialog(self.w, store.list_tasks())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            dialog.confirm_discard()
        self.assertEqual(len(store.list_tasks()), 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            lock = lock_task(second.ticket)
            try:
                with patch.object(QMessageBox, "warning") as warning:
                    dialog.confirm_discard()
                    warning.assert_called_once()
            finally:
                lock.unlock()
            dialog.confirm_discard()
            self.assertEqual(dialog.selected.job, first)
            self.assertEqual(len(store.list_tasks()), 1)
            dialog.confirm_discard()
        self.assertEqual(store.list_tasks(), [])
