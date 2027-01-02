"""Pure scan decisions and source validation, without any network or user history."""

import unittest
from unittest.mock import AsyncMock

from facebook_downloader.cli import BatchTotals
from facebook_downloader.inputs import load_targets, parse_target
from facebook_downloader.model import ROOT, Media
from facebook_downloader.scan_report import scan_note
from facebook_downloader.scanner import GridLinks, ScanProgress


class ScanLogic(unittest.IsolatedAsyncioTestCase):
    def test_one_url_per_input_and_no_disclosure(self):
        url = ROOT + "/profile.php?id=5&sk=photos&ref=private"
        self.assertEqual(parse_target(" " + url + " "), Media("photos", "5"))
        for joined in (url + " " + url, url + url, url + "\n" + url):
            with self.assertRaisesRegex(ValueError, "argument 1") as error:
                load_targets([joined])
            self.assertNotIn("private", str(error.exception))

    def test_repeated_grid_preserves_first_seen_order_and_limit(self):
        parser = GridLinks("photo")
        links = [
            ROOT + "/photo.php?fbid=1",
            ROOT + "/photo/?fbid=1&type=3",
            ROOT + "/reel/7",
            ROOT + "/photo.php?fbid=2",
            ROOT + "/photo.php?fbid=3",
        ]
        first = parser.new_items(links, set(), 2)
        self.assertEqual(first, [Media("photo", "1"), Media("photo", "2")])
        self.assertEqual(parser.parse.cache_info().misses, 4)
        self.assertEqual(
            parser.new_items(links, set(first), None), [Media("photo", "3")]
        )
        self.assertEqual(parser.parse.cache_info().hits, 4)
        self.assertEqual(GridLinks("photo").parse.cache_info().currsize, 0)

    async def test_footer_must_stay_quiet_after_busy_or_changed_edge(self):
        page = AsyncMock()
        page.evaluate.return_value = True
        state = ScanProgress(idle_limit=2)
        grid = {
            "marker": "Friends",
            "boundary": True,
            "links": ["a"],
            "busy": False,
            "bottom": 350,
            "scrollY": 0,
        }
        for busy in (False, False, True, False, False, False):
            grid["busy"] = busy
            self.assertIsNone(await state.observe(page, grid, fresh=False))
        self.assertEqual(page.evaluate.await_count, 4)
        grid["links"] = ["b"]
        for _ in range(3):
            self.assertIsNone(await state.observe(page, grid, fresh=False))
        self.assertEqual(await state.observe(page, grid, fresh=False), "grid-end")

    async def test_busy_page_has_bounded_wait(self):
        state = ScanProgress(idle_limit=1)
        page = AsyncMock()
        grid = {
            "marker": "",
            "boundary": False,
            "links": [],
            "busy": True,
            "bottom": 0,
            "scrollY": 0,
        }
        for _ in range(4):
            self.assertIsNone(await state.observe(page, grid, fresh=False))
        self.assertEqual(await state.observe(page, grid, fresh=False), "stalled")
        page.evaluate.assert_not_awaited()

    def test_scan_and_item_failures_remain_separate(self):
        totals = BatchTotals(scanned=5, skipped=2, saved=2, failed=1, scan_errors=3)
        self.assertEqual(totals.summary(True), "Discovered=5 ScanErrors=3")
        self.assertEqual(
            totals.summary(False),
            "Selected=5 Saved=2 Skipped=2 Errors=1 Files=2 Deferred=0 Unprocessed=0 ScanErrors=3",
        )
        self.assertIn("coverage uncertain", scan_note("grid-end"))
        self.assertEqual(scan_note("resume"), "")
