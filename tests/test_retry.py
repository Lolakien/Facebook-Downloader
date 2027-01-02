import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from facebook_downloader.browser import StopRun
from facebook_downloader.history import History
from facebook_downloader.media import TemporaryFailure
from facebook_downloader.model import Media
from facebook_downloader.queue import RETRY_DELAYS, download


class RetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.history = History(Path(tmp.name))
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.history.output / "runs"))
        self.addCleanup(self.history.close)
        self.jobs = [(Media("photo", str(i)), "Demo") for i in (1, 2)]
        self.history.add(Media("photos", "9"), "Demo", [i for i, _ in self.jobs])

    async def test_other_photo_first_then_retry(self):
        first, second = [
            self.history.destination(Media("photos", "9")) / (item.id + ".jpg")
            for item, _ in self.jobs
        ]
        for f in (first, second):
            f.write_bytes(b"image")
        with (
            patch(
                "facebook_downloader.queue.photo",
                side_effect=[
                    TemporaryFailure("Cannot confirm photo viewer and ID"),
                    second,
                    first,
                ],
            ) as worker,
            patch("facebook_downloader.queue.RETRY_DELAYS", (0.05,)),
        ):
            self.assertEqual(
                await download(
                    AsyncMock(), self.history, self.jobs, source=Media("photos", "9")
                ),
                0,
            )
            self.assertEqual(
                [call.args[1].id for call in worker.await_args_list], ["1", "2", "1"]
            )
            self.assertTrue(
                all(self.history.done(Media("photos", "9"), i) for i, _ in self.jobs)
            )

    async def test_retry_budget(self):
        self.assertEqual(RETRY_DELAYS, (2, 5, 10))
        with (
            patch(
                "facebook_downloader.queue.photo", side_effect=TimeoutError
            ) as worker,
            patch("facebook_downloader.queue.RETRY_DELAYS", (0, 0, 0)),
        ):
            self.assertEqual(
                await download(
                    AsyncMock(),
                    self.history,
                    self.jobs[:1],
                    source=Media("photos", "9"),
                ),
                1,
            )
            self.assertEqual(worker.await_count, 4)
            self.assertFalse(self.history.done(Media("photos", "9"), self.jobs[0][0]))

    async def test_stop_discards_retry(self):
        with patch(
            "facebook_downloader.queue.photo",
            side_effect=[TimeoutError(), StopRun("rate limit")],
        ) as worker:
            with self.assertRaises(StopRun):
                await download(
                    AsyncMock(), self.history, self.jobs, source=Media("photos", "9")
                )
            self.assertEqual(worker.await_count, 2)

    async def test_no_retry_permanent(self):
        with patch(
            "facebook_downloader.queue.photo", side_effect=ValueError("HTTP 404")
        ) as worker:
            self.assertEqual(
                await download(
                    AsyncMock(),
                    self.history,
                    self.jobs[:1],
                    source=Media("photos", "9"),
                ),
                1,
            )
            self.assertEqual(worker.await_count, 1)

    async def test_reel_retries_503_then_stops_on_429(self):
        from yt_dlp.utils import DownloadError

        item = Media("reel", "15")
        self.history.add(Media("reels_tab", "9"), "Demo", [item])
        context = AsyncMock()
        context.cookies.return_value = []
        with (
            patch("facebook_downloader.media.YoutubeDL") as ydl,
            patch("facebook_downloader.queue.RETRY_DELAYS", (0, 0, 0)),
        ):
            extract = ydl.return_value.__enter__.return_value.extract_info
            extract.side_effect = [
                DownloadError("HTTP Error 503"),
                DownloadError("HTTP Error 429"),
            ]
            with self.assertRaisesRegex(StopRun, "limited access"):
                await download(
                    context,
                    self.history,
                    [(item, "Demo")],
                    source=Media("reels_tab", "9"),
                )
            self.assertEqual(extract.call_count, 2)
