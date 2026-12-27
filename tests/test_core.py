import asyncio
import contextlib
import io
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image, UnidentifiedImageError
from yt_dlp import YoutubeDL
from yt_dlp.extractor.common import InfoExtractor

from facebook_downloader.browser import StopRun
from facebook_downloader.history import History
from facebook_downloader.media import image_host, reel, save_image, scoped_session
from facebook_downloader.model import (
    ROOT,
    Media,
    clean_name,
    parse_link,
    target_url,
)
from facebook_downloader.queue import download


class Storage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = Media("reels_tab", "42")
        self.history = History(self.folder)
        self.addCleanup(self.history.close)

    def test_supported_forms(self):
        for kind, links in {
            "reel": ["/reel/7/?ref=share", "/reels/7"],
            "photo": [
                "/photo/?fbid=7&set=123",
                "/photo.php?fbid=7",
                "/demo/photos/a.9/7/",
            ],
            "photos": ["/profile.php?sk=photos&id=7"],
            "reels_tab": ["/profile.php?id=7&sk=reels_tab"],
        }.items():
            for link in links:
                item = Media(kind, "7")
                self.assertEqual(parse_link(ROOT + link), item)
                self.assertEqual(parse_link(target_url(item)), item)

    def test_reject_bad_urls(self):
        for url in [
            "https://www.facebook.com.example.org/reel/1",
            ROOT + "/photo.php?fbid=1&fbid=2",
            ROOT + "/reel/invalid",
            ROOT + "/profile.php?id=12&sk=posts",
            ROOT + "/photo.php?id=12",
            "https://www.facebook.com@other.test/reel/7",
            "file:///tmp/file",
        ]:
            self.assertIsNone(parse_link(url))

    def test_history_resume_and_truncated_file(self):
        item = Media("reel", "7")
        self.history.add(self.source, "Demo", [item, item])
        self.assertFalse(self.history.done(item))
        path = self.folder / "Demo-1080p-7.mp4"
        path.write_bytes(b"video")
        self.history.finish(item, path)
        with contextlib.closing(History(self.folder)) as reopened:
            self.assertEqual(reopened.items(self.source), [(item, "Demo")])
            self.assertTrue(reopened.done(item))
            path.write_bytes(b"v")
            self.assertFalse(reopened.done(item))
            path.unlink()
            self.assertFalse(reopened.done(item))

    def test_legacy_scan_is_not_resumed_but_files_are_reused(self):
        item = Media("reel", "5")
        self.history.add(self.source, "Demo", [item, Media("reel", "8")])
        file = self.folder / "5.mp4"
        file.write_bytes(b"fixture")
        self.history.finish(item, file)
        with self.history.db:
            self.history.db.execute(
                "UPDATE sources SET source=?", (target_url(self.source),)
            )
        self.assertEqual(self.history.items(self.source), [])
        self.history.add(self.source, "Demo", [item])
        self.assertEqual(self.history.items(self.source), [(item, "Demo")])
        self.assertTrue(self.history.done(item))

    def test_large_scan(self):
        items = [Media("reel", str(n)) for n in range(2000)]
        self.history.add(self.source, "Demo", items + items)
        self.assertEqual(len(self.history.items(self.source)), 2000)

    def test_file_and_image(self):
        self.assertEqual(clean_name("..a:b/c*?  "), "a_b_c_")
        img = io.BytesIO()
        Image.new("RGB", (410, 320)).save(img, "PNG")
        item = Media("photo", "9")
        dest = save_image(img.getvalue(), "Demo", item, self.folder)
        self.assertEqual(dest.name, "Demo-410x320-9.png")
        with self.assertRaises(UnidentifiedImageError):
            save_image(b"<html>login</html>", "Demo", item, self.folder)
        with self.assertRaises(FileExistsError):
            save_image(img.getvalue(), "Demo", item, self.folder)
        self.assertEqual(dest.read_bytes(), img.getvalue())

    def test_cdn_scope(self):
        self.assertTrue(image_host("https://static.fbcdn.net/a.jpg"))
        for url in (
            "https://static.fbcdn.net.other.org/a",
            "http://static.fbcdn.net/a",
            "https://bad.test/a",
        ):
            self.assertFalse(image_host(url))

    def test_temporary_session_scope(self):
        with YoutubeDL({"quiet": True, "cachedir": False}) as ydl:
            scoped_session(
                ydl,
                [
                    {
                        "domain": d,
                        "name": "sample",
                        "value": "fixture",
                        "path": "/",
                        "expires": -1,
                    }
                    for d in (".facebook.com", "other.example")
                ],
            )
            self.assertEqual(len(ydl.cookiejar), 1)
            self.assertFalse(ydl.cookiejar.filename)
            self.assertTrue(
                ydl.cookiejar.get_cookies_for_url("https://m.facebook.com/watch/")
            )
            self.assertFalse(ydl.cookiejar.get_cookies_for_url("https://example.com/"))

    def test_parallel_limit_and_one_failed_item(self):
        context = AsyncMock()
        context.cookies.return_value = []
        jobs = [(Media("reel", str(i)), "Demo") for i in range(9)]
        self.history.add(self.source, "Demo", [i for i, _ in jobs])
        active = peak = 0
        lock = threading.Lock()

        def fake(item, name, output, cookies, stop):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            time.sleep(0.05)
            with lock:
                active -= 1
            if item.id == "4":
                raise ValueError("private URL should not be logged")
            path = output / item.id
            path.write_bytes(b"video")
            return path

        with (
            patch("facebook_downloader.queue.reel", fake),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(asyncio.run(download(context, self.history, jobs)), 1)
        self.assertNotIn("private URL", out.getvalue())
        context.cookies.assert_awaited_once()
        self.assertEqual(peak, 3)
        self.assertEqual(sum(self.history.done(i) for i, _ in jobs), 8)

    def test_rate_limit_stops_queue(self):
        jobs = [(Media("photo", str(n)), "Demo") for n in range(6)]
        with patch(
            "facebook_downloader.queue.photo", side_effect=StopRun("rate limit")
        ) as fake:
            with self.assertRaises(StopRun):
                asyncio.run(download(AsyncMock(), self.history, jobs))
            fake.assert_awaited_once()

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires FFmpeg"
    )
    def test_real_ytdlp_local_video(self):
        clip = self.folder / "fixture.mp4"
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
            path = reel(
                Media("reel", "123"), "Demo", self.folder, [], threading.Event()
            )
        self.assertEqual(path.name, "Demo-90p-123.mp4")
        self.assertEqual(path.read_bytes(), body)
