"""Regression checks using synthetic files and intercepted browser traffic."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from playwright.async_api import async_playwright

from facebook_downloader import media, queue, scanner
from facebook_downloader.browser import StopRun
from facebook_downloader.history import History
from facebook_downloader.model import Media


class Facebook(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.output / "runs"))
        self.db = History(self.output)
        self.addCleanup(self.db.close)
        self.tab, self.item = Media("photos", "123"), Media("photo", "5")
        self.folder = self.db.destination(self.tab)
        im = io.BytesIO()
        Image.new("RGB", (40, 40), "blue").save(im, "PNG")
        self.png = im.getvalue()

    async def browser(self, html, background=False):
        pw = await self.enterAsyncContext(async_playwright())
        browser = await pw.chromium.launch(executable_path=os.getenv("TEST_CHROMIUM"))
        self.addAsyncCleanup(browser.close)
        context = await browser.new_context(service_workers="block")
        self.addAsyncCleanup(context.close)
        self.background_codes = []

        async def offline(route):
            if route.request.resource_type == "document":
                return await route.fulfill(content_type="text/html", body=html)
            if background and route.request.url.endswith("/test-grid"):
                self.background_codes.append(429)
                return await route.fulfill(status=429, body="limited")
            return await route.abort()

        await context.route("**/*", offline)
        return context

    async def test_FB01_redirect(self):
        html = """<script>history.replaceState({}, '', '/home.php')</script>
            <main><h1>Different</h1><div role="grid"><a href="/photo.php?fbid=5">A</a></div></main>"""
        ctx = await self.browser(html)
        try:
            await scanner.collect(ctx, self.tab, self.db, 1, delay=0.03)
        except (ValueError, StopRun):
            pass
        self.assertEqual(
            self.db.items(self.tab), [], "Unconfirmed account written under ID 123"
        )

    async def test_FB02_background_limit(self):
        html = """<main><div role="grid"></div></main>
                  <script>fetch('/test-grid').then(r => {
                    if (r.status === 429) document.querySelector('div').innerHTML =
                      '<a href="/photo.php?fbid=5">A</a>'
                  })</script>"""
        ctx = await self.browser(html, True)
        try:
            outcome = await scanner.collect(ctx, self.tab, self.db, 1, delay=0.05)
        except StopRun:
            return
        self.assertIn(429, self.background_codes)
        self.fail(f"After simulated XHR 429 the scan returned {outcome}")

    async def test_FB03_changed_same_length(self):
        self.db.add(self.tab, "demo", [self.item])
        path = media.save_image(self.png, "demo", self.item, self.folder)
        self.db.finish(self.tab, self.item, path)
        path.write_bytes(b"x" * len(self.png))
        self.assertFalse(
            self.db.done(self.tab, self.item), "Same-size invalid image reported as done"
        )

    async def test_FB04_recover_truncated(self):
        self.db.add(self.tab, "demo", [self.item])
        path = media.save_image(self.png, "demo", self.item, self.folder)
        self.db.finish(self.tab, self.item, path)
        path.write_bytes(b"x")
        jobs = self.db.pending(self.tab)
        self.assertEqual(len(jobs), 1)

        async def local_photo(ctx, item, name, folder):
            return media.save_image(self.png, name, item, folder)

        with patch.object(queue, "photo", local_photo):
            errors = await queue.download(Mock(), self.db, jobs, source=self.tab)
        self.assertEqual(errors, 0, "Resume cannot publish the validated replacement")
        self.assertTrue(self.db.done(self.tab, self.item))

    async def test_FB05_orphan(self):
        self.db.add(self.tab, "demo", [self.item])

        async def local_photo(ctx, item, name, folder):
            return media.save_image(self.png, name, item, folder)

        with patch.object(queue, "photo", local_photo):
            with patch.object(self.db, "finish", side_effect=OSError("I/O")):
                await queue.download(
                    Mock(), self.db, self.db.pending(self.tab), source=self.tab
                )
            errors = await queue.download(
                Mock(), self.db, self.db.pending(self.tab), source=self.tab
            )
        self.assertEqual(errors, 0, "A failed SQLite update left a file blocking recovery")

    async def test_FB06_no_overwrite(self):
        staged = self.output / "temporary.png"
        staged.write_bytes(self.png)
        dest = self.folder / "demo-40x40-5.png"
        original_check = Path.is_symlink
        written = []

        def second_writer(path):
            result = original_check(path)
            if path == dest and not written:
                path.write_bytes(b"preserve")
                written.append(True)
            return result

        with patch.object(Path, "is_symlink", second_writer):
            try:
                media.publish(staged, self.folder, "demo", "40x40", self.item)
            except FileExistsError:
                pass
        self.assertTrue(written, "Review the injection point if publication changes")
        self.assertEqual(dest.read_bytes(), b"preserve", "Second writer was overwritten")

    async def test_FB07_repeated_reel_denial(self):
        source = Media("reels_tab", "123")
        jobs = [(Media("reel", str(i)), "demo") for i in range(10)]
        self.db.add(source, "demo", [i for i, _ in jobs])
        ctx = Mock(cookies=AsyncMock(return_value=[]))
        with patch.object(media, "YoutubeDL") as ydl:
            call = ydl.return_value.__enter__.return_value.extract_info
            call.side_effect = media.DownloadError("HTTP Error 403: Forbidden")
            try:
                await queue.download(ctx, self.db, jobs, source=source)
            except StopRun:
                pass
            self.assertLess(
                call.call_count, len(jobs), "All ten items attempted after repeated denials"
            )

    async def test_FB08_unrelated_larger_photo(self):
        html = """<main>
          <img id="expected" width=220 height=220 src="https://pic.fbcdn.net/target.png">
          <img id="unrelated" width=500 height=400 src="https://pic.fbcdn.net/unrelated.png">
        </main>"""
        ctx = await self.browser(html)
        await ctx.route(
            "https://pic.fbcdn.net/*",
            lambda route: route.fulfill(content_type="image/png", body=self.png),
        )
        resp = Mock(
            status=200,
            ok=True,
            headers={"content-type": "image/png"},
            body=AsyncMock(return_value=self.png),
            dispose=AsyncMock(),
        )
        task = Mock(new_page=ctx.new_page)
        task.request.get = AsyncMock(return_value=resp)
        try:
            await media.photo(task, self.item, "demo", self.folder)
        except media.TemporaryFailure:
            return
        chosen = task.request.get.await_args.args[0]
        self.assertFalse(
            chosen.endswith("unrelated.png"), "Largest image chosen without ID evidence"
        )

    async def test_interrupted_queue_log_has_no_signed_url(self):
        import json
        jobs = [(Media("photo", str(i)), "demo") for i in range(3)]
        self.db.add(self.tab, "demo", [m for m, _ in jobs])
        with (
            patch.object(queue, "photo", side_effect=StopRun("https://private.invalid/signed")),
            self.assertRaises(StopRun),
        ):
            await queue.download(Mock(), self.db, jobs, source=self.tab)
        text = next((self.output / "runs").glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("private.invalid", text)
        run = json.loads(text)
        self.assertEqual(run["stopped"], "CHECK_ACCESS")
        self.assertEqual(run["unprocessed"], run["selected"])

    async def test_repair_keeps_previous_bytes(self):
        self.db.add(self.tab, "demo", [self.item])
        path = media.save_image(self.png, "demo", self.item, self.folder)
        self.db.finish(self.tab, self.item, path)
        path.write_bytes(b"damaged")
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            staged = media.save_image(self.png, "demo", self.item, Path(tmp))
            self.db.install(self.tab, self.item, staged)
        self.assertEqual(path.read_bytes(), self.png)
        self.assertEqual(next(self.folder.glob(".backup-*/*")).read_bytes(), b"damaged")
