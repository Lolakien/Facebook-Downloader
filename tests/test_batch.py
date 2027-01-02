import io
import tempfile
import unittest
from contextlib import asynccontextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from facebook_downloader.cli import run
from facebook_downloader.history import History
from facebook_downloader.inputs import load_targets
from facebook_downloader.model import ROOT, Media, target_url


class BatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.root / "runs"))
        self.history = History(self.root)
        self.addCleanup(self.history.close)
        self.file = self.root / "profiles.txt"

    def test_input_order_bom_comments_duplicate_tabs(self):
        self.file.write_text(
            f"# list\n\n{ROOT}/profile.php?id=12&sk=reels_tab\n{ROOT}/Demo.Name/photos/\n{ROOT}/demo.name/photos?ref=x\n{ROOT}/demo.name/reels/\n",
            encoding="utf-8-sig",
        )
        targets = load_targets([ROOT + "/profile.php?id=12&sk=photos"], self.file)
        self.assertEqual(
            targets,
            [
                Media("photos", "12"),
                Media("reels_tab", "12"),
                Media("photos", "demo.name"),
                Media("reels_tab", "demo.name"),
            ],
        )
        self.assertEqual(load_targets([target_url(t) for t in targets]), targets)

    def test_reject_bad_source_without_disclosing_link(self):
        self.file.write_text(
            f"{ROOT}/profile.php?id=17&sk=photos\n# comment\n{ROOT}/../photos?private=yes",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "line 3") as exc:
            load_targets([], self.file)
        self.assertNotIn("private", str(exc.exception))

    def test_reject_non_tab_sources_in_arguments_and_file(self):
        valid = ROOT + "/demo/photos"
        for path in (
            "/profile.php?id=123",
            "/demo/",
            "/reel/7",
            "/reels/7",
            "/photo.php?fbid=7",
            "/photo/?fbid=7",
            "/demo/photos/a.9/7/",
            "/demo/posts/7",
            "/media/set/?set=a.7",
            "/profile.php?id=1&sk=photos&sk=reels_tab",
            "/groups/123/photos",
            "/demo/videos",
        ):
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "argument 2"):
                    load_targets([valid, ROOT + path])
                self.file.write_text(valid + "\n" + ROOT + path, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "line 2"):
                    load_targets([], self.file)

    def test_profile_file_and_shared_id(self):
        a, b = Media("photos", "42"), Media("photos", "43")
        item = Media("photo", "22")
        self.history.add(a, "One", [item])
        self.history.add(b, "Two", [item])
        self.assertEqual(self.history.items(a), [(item, "One")])
        self.assertEqual(self.history.items(b), [(item, "Two")])
        old = self.history.destination(a) / "shared.jpg"
        old.write_bytes(b"old")
        self.history.finish(a, item, old)
        self.assertTrue(self.history.done(a, item))
        self.assertFalse(self.history.done(b, item))

    async def test_many_profiles_one_login_duplicate_and_resume(self):
        sources = [Media("photos", str(i)) for i in range(1, 101)]
        args = SimpleNamespace(name=None, limit=None, scan_only=False, resume=False)

        @asynccontextmanager
        async def browser():
            yield object()

        async def scan(ctx, source, history, limit, name):
            items = [Media("photo", source.id), Media("photo", "500")]
            history.add(source, "Same name", items)
            return [(item, "Same name") for item in items], "grid-end"

        async def photo(ctx, item, name, output):
            file = output / (item.id + ".jpg")
            file.write_bytes(b"fixture")
            return file

        log = io.StringIO()
        with (
            redirect_stdout(log),
            patch("facebook_downloader.cli.session", browser),
            patch("facebook_downloader.cli.login") as login,
            patch("facebook_downloader.cli.collect", side_effect=scan) as collector,
            patch("facebook_downloader.queue.photo", side_effect=photo) as worker,
        ):
            self.assertEqual(await run(args, sources, self.history), 0)
            login.assert_awaited_once()
            self.assertIn("Selected=200 Saved=200 Skipped=0 Errors=0", log.getvalue())
            self.assertIn("Full coverage cannot be verified", log.getvalue())
            self.assertEqual(worker.await_count, 200)
            self.assertEqual(len(list(self.root.glob("Profile_*/Photos"))), 100)
            self.assertTrue((self.root / "Profile_1/Photos/500.jpg").is_file())
            self.assertEqual(await run(args, sources[:1], self.history), 0)
            self.assertIn("Selected=2 Saved=0 Skipped=2 Errors=0", log.getvalue())
            self.assertEqual(worker.await_count, 200)
            self.assertFalse((self.root / "global_index.sqlite3").exists())
            missing = self.root / "Profile_71/Photos/71.jpg"
            missing.unlink()
            args.resume = True
            reopened = History(self.root)
            self.addCleanup(reopened.close)
            self.assertEqual(
                await run(args, [Media("photos", "999"), *sources], reopened), 1
            )
            self.assertTrue(missing.is_file())
            self.assertEqual(collector.await_count, 101)
            self.assertEqual(worker.await_count, 201)
