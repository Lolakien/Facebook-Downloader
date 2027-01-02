"""Offline range server and real yt-dlp, including interrupted split Reel streams."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from yt_dlp.extractor.common import InfoExtractor

from facebook_downloader.browser import StopRun
from facebook_downloader.events import observer, report
from facebook_downloader.gui_worker import execute
from facebook_downloader.history import History
from facebook_downloader.media import ReelDenied, reel
from facebook_downloader.model import Media
from facebook_downloader.partial import ReelYoutubeDL, active_cache
from facebook_downloader.recovery import BOTH, Job, RecoveryStore


class RangeServer(BaseHTTPRequestHandler):
    def do_GET(self):
        fixture = self.server.fixture
        key = self.path.split("?")[0]
        body = fixture.content[key]
        request = self.headers.get("Range")
        fixture.calls.append((key, request))
        offset = 0
        if request and isinstance(fixture.mode, int):
            self.send_error(fixture.mode)
            return
        if request and fixture.mode != "ignore":
            offset = int(request[6:-1])
            self.send_response(206)
            start = 0 if fixture.mode == "wrong" else offset
            total = len(body) + (fixture.mode == "size")
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{total}")
        else:
            self.send_response(200)
        if fixture.tag:
            self.send_header("ETag", fixture.tag)
        self.send_header("Content-Length", str(len(body) - offset))
        self.end_headers()
        with suppress(OSError):
            self.wfile.write(body[offset:])

    def log_message(self, *args):
        pass


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = RecoveryStore(self.root / "app" / "recovery.sqlite3")
        self.job = Job(Media("reels_tab", "321"), self.root, BOTH, 1)
        self.ticket = self.store.register(self.job).ticket
        self.item = Media("reel", "123")
        self.ticket.pin([(self.item, "Demo")])
        self.mode = "valid"
        self.tag = '"private-validator"'
        self.calls = []
        self.content = {"/v": bytes(range(256)) * 400}
        server = ThreadingHTTPServer(("127.0.0.1", 0), RangeServer)
        server.fixture = self
        self.addCleanup(server.server_close)
        threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.events = []
        token = observer.set(lambda *args: self.events.append(args))
        self.addCleanup(observer.reset, token)

    def transfer(self, cancel=0, ticket=None, fmt="v"):
        ticket = ticket or self.ticket

        def progress(state):
            if cancel and state["downloaded_bytes"] >= cancel:
                raise asyncio.CancelledError

        with ticket.track([]), tempfile.TemporaryDirectory(dir=self.root) as tmp:
            opts = {
                "progress_hooks": [progress],
                "quiet": True,
                "noprogress": True,
                "retries": 0,
                "cachedir": False,
            }
            with ReelYoutubeDL(opts, auto_init=False) as ydl:
                ydl.expected_id = self.item.id
                name = Path(tmp) / "media.mp4"
                info = {
                    "id": "123",
                    "ext": "mp4",
                    "format_id": fmt,
                    "protocol": "http",
                    "url": f"{self.url}/v?sig=secret-{len(self.calls)}",
                }
                self.assertTrue(ydl.dl(str(name), info)[0])
                return name.read_bytes()

    def interrupt(self):
        with self.assertRaises(asyncio.CancelledError):
            self.transfer(cancel=4096)
        (part,) = self.ticket.cache.glob("*.part")
        self.assertGreater(part.stat().st_size, 0)
        self.assertLess(part.stat().st_size, len(self.content["/v"]))
        return part

    def test_stop_reopen_renewed_signature_and_cleanup(self):
        part = self.interrupt()
        offset = part.stat().st_size
        meta = part.with_suffix(".json").read_text()
        for secret in ("secret", "private-validator", "http"):
            self.assertNotIn(secret, meta)
        self.assertIsNone(active_cache.get())
        job = RecoveryStore(self.store.path).list_tasks()[0].job
        self.assertEqual(self.transfer(ticket=job.ticket), self.content["/v"])
        self.assertEqual(self.calls, [("/v", None), ("/v", f"bytes={offset}-")])
        self.assertIn(("resumed", "123", offset, len(self.content["/v"])), self.events)
        with job.ticket.track([]):
            report("item", self.item, "Completed", Path("file.mp4"))
        self.assertFalse(job.ticket.cache.exists())

    def test_corrupt_prefix_or_metadata_restarts(self):
        for kind in ("bytes", "truncated", "json"):
            with self.subTest(kind=kind):
                part = self.interrupt()
                if kind == "json":
                    part.with_suffix(".json").write_text("{")
                else:
                    part.write_bytes(
                        b"x" * (part.stat().st_size if kind == "bytes" else 5)
                    )
                self.assertEqual(self.transfer(), self.content["/v"])
                self.assertIsNone(self.calls[-1][1])
                self.ticket.discard()
                self.ticket = self.store.register(self.job).ticket

    def test_changed_response_restarts_without_splicing(self):
        for mode in ("ignore", "wrong", "size", 416, "changed", "missing"):
            with self.subTest(mode=mode):
                self.tag = '"first"'
                self.mode = "valid"
                part = self.interrupt()
                length = part.stat().st_size
                self.mode = mode
                if mode == "changed":
                    self.tag = '"second"'
                elif mode == "missing":
                    self.tag = None
                self.content["/v"] = self.content["/v"][::-1]
                self.calls.clear()
                self.assertEqual(self.transfer(), self.content["/v"])
                expected = [("/v", f"bytes={length}-")]
                if mode != "ignore":
                    expected.append(("/v", None))
                self.assertEqual(self.calls, expected)
                self.ticket.discard()
                self.ticket = self.store.register(self.job).ticket

    def test_weak_or_missing_validator_uses_normal_download(self):
        for tag in (None, 'W/"weak"'):
            self.tag = tag
            with self.assertRaises(asyncio.CancelledError):
                self.transfer(cancel=4096)
            self.assertFalse(self.ticket.cache.exists())
            self.assertEqual(self.transfer(), self.content["/v"])
            self.assertIsNone(self.calls[-1][1])

    def test_discard_only_own_files_and_keep_legacy_part(self):
        part = self.interrupt()
        other = self.store.register(self.job).ticket
        orphan = self.root / "tmpcqm57yzd" / "media.f1821855582455635v.mp4.part"
        orphan.parent.mkdir()
        orphan.write_bytes(b"old")
        foreign = part.parent / "user.mp4.part"
        foreign.write_bytes(b"user")
        self.transfer(ticket=other)
        self.transfer(fmt="other")
        self.assertTrue(all(value is None for _, value in self.calls))
        self.ticket.discard()
        self.assertTrue(other.cache.exists())
        self.assertEqual(orphan.read_bytes(), b"old")
        self.assertEqual(foreign.read_bytes(), b"user")
        self.assertFalse(part.exists())

    def test_uncommitted_tail_is_ignored(self):
        part = self.interrupt()
        offset = part.stat().st_size
        with part.open("ab") as stream:
            stream.write(b"not committed")
        self.assertEqual(self.transfer(), self.content["/v"])
        self.assertEqual(self.calls[-1][1], f"bytes={offset}-")

    def test_repeated_interruptions_advance_checkpoint(self):
        self.content["/v"] *= 30
        one = self.interrupt().stat().st_size
        second = self.transfer(cancel=False, fmt="other")
        self.assertEqual(second, self.content["/v"])
        with self.assertRaises(asyncio.CancelledError):
            self.transfer(cancel=one + 2048)
        part = next(
            p
            for p in self.ticket.cache.glob("*.part")
            if p.stat().st_size < len(second)
        )
        self.assertGreater(part.stat().st_size, one)
        self.assertEqual(self.transfer(), second)
        self.assertEqual(self.calls[-2][1], f"bytes={one}-")

    def test_linked_cache_directory_is_never_followed(self):
        external = self.root / "elsewhere"
        external.mkdir()
        try:
            self.ticket.cache.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("Cannot create directory links on this system")
        self.assertEqual(self.transfer(), self.content["/v"])
        self.assertFalse(list(external.iterdir()))
        keep = external / ("123-" + "a" * 32 + ".part")
        keep.write_bytes(b"keep")
        self.ticket.discard()
        self.assertEqual(keep.read_bytes(), b"keep")

    def test_inaccessible_cache_does_not_break_transfer(self):
        self.ticket.cache.write_bytes(b"foreign")
        self.assertEqual(self.transfer(), self.content["/v"])
        self.ticket.discard()
        self.assertEqual(self.ticket.cache.read_bytes(), b"foreign")

    def test_hard_exit_keeps_only_verified_bytes(self):
        code = """
import os,sys
from pathlib import Path
from facebook_downloader.partial import ReelYoutubeDL, active_cache
active_cache.set(Path(sys.argv[1]))
def kill(data):
    if data["downloaded_bytes"]>=4096:
        os._exit(23)
with ReelYoutubeDL({"quiet":True,"noprogress":True,"progress_hooks":[kill]},auto_init=False) as ydl:
    ydl.expected_id="123"
    ydl.dl("test.mp4", {"id":"123","ext":"mp4","format_id":"v","protocol":"http","url":sys.argv[2]})
"""
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.ticket.cache), self.url + "/v"],
            cwd=self.root,
            check=False,
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode, 23)
        (meta,) = self.ticket.cache.glob("*.json")
        offset = json.loads(meta.read_text())["count"]
        self.assertEqual(self.transfer(), self.content["/v"])
        self.assertEqual(self.calls[-1][1], f"bytes={offset}-")

    def extractor(self, split=False, stop_audio=False):
        fixture = self

        class FixtureIE(InfoExtractor):
            _VALID_URL = r"https://www\.facebook\.com/reel/(?P<id>\d+)"

            def _real_extract(self, url):
                data = {"id": self._match_id(url), "title": "Demo"}
                video = {"url": fixture.url + "/v", "ext": "mp4", "format_id": "v"}
                if split:
                    video.update(vcodec="mpeg4", acodec="none")
                    audio = {
                        "url": fixture.url + "/a",
                        "ext": "m4a",
                        "format_id": "a",
                        "vcodec": "none",
                        "acodec": "aac",
                    }
                    data["formats"] = [video, audio]
                else:
                    data.update(video)
                return data

        def local_ydl(opts):
            def cancel(state):
                if stop_audio and state["info_dict"]["format_id"] == "a":
                    raise asyncio.CancelledError

            opts["progress_hooks"].insert(0, cancel)
            ydl = ReelYoutubeDL(opts, auto_init=False)
            ydl.add_info_extractor(FixtureIE())
            return ydl

        return patch("facebook_downloader.media.YoutubeDL", local_ydl)

    def run_reel(self):
        stop = threading.Event()
        with self.ticket.track([]), self.extractor():
            return reel(self.item, "Demo", self.root, [], stop)

    def test_auth_errors_never_retry_with_full_body(self):
        self.interrupt()
        for code, error in ((403, ReelDenied), (429, StopRun), (401, StopRun)):
            self.calls.clear()
            self.mode = code
            with self.assertRaises(error):
                self.run_reel()
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(self.calls[0][1])

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires FFmpeg"
    )
    def test_split_tracks_resume_and_merge(self):
        for key, src, codec, ext in (
            ("/v", "testsrc2=s=90x160:d=1", "mpeg4", "mp4"),
            ("/a", "sine=duration=1", "aac", "m4a"),
        ):
            clip = self.root / f"source.{ext}"
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    src,
                    "-c",
                    codec,
                    str(clip),
                ],
                check=True,
            )
            self.content[key] = clip.read_bytes()
        with closing(History(self.root)) as history:
            history.add(self.job.source, "Demo", [self.item])
        context = Mock(cookies=AsyncMock(return_value=[]))

        def restored():
            job = RecoveryStore(self.store.path).list_tasks()[0].job
            return asyncio.run(execute(context, job))

        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.root / "runs"))
        with (
            self.extractor(True, stop_audio=True),
            self.assertRaises(asyncio.CancelledError),
        ):
            restored()
        self.assertEqual(len(list(self.ticket.cache.glob("*.part"))), 2)
        self.calls.clear()
        with self.extractor(True):
            self.assertEqual(restored(), "Finished")
        self.assertFalse(self.ticket.cache.exists())
        self.assertEqual(self.store.list_tasks(), [])
        with closing(History(self.root)) as history:
            result = history.completed_path(self.job.source, self.item)
        self.assertIsNotNone(result)
        self.assertEqual(
            self.calls,
            [("/v", f"bytes={len(self.content['/v']) - 1}-"), ("/a", "bytes=1024-")],
        )
        streams = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "json",
                str(result),
            ]
        )
        self.assertEqual(
            {s["codec_type"] for s in json.loads(streams)["streams"]},
            {"audio", "video"},
        )
