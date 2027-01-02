"""Browser tests intercept all page traffic and never contact Facebook."""

import asyncio
import io
import os
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
from playwright.async_api import async_playwright

from facebook_downloader.browser import StopRun, login, session
from facebook_downloader.cli import run
from facebook_downloader.history import History
from facebook_downloader.media import TemporaryFailure, photo
from facebook_downloader.model import Media
from facebook_downloader.scanner import collect

GRID_PAGE = """
<main style="height:1900px">
  <h1>Example</h1>
  <header><a href="/photo.php?fbid=987">Avatar</a></header>
  <div role="navigation"><a href="/reel/999">Unrelated</a></div>
  <div id="grid" role="grid"></div>
</main>
<script>
let n=1;
function render(){
  grid.innerHTML = '<a href="/reel/'+n+'/">Video</a>'+
    '<a href="/reel/'+n+'/?ref=foo">duplicate</a>'+
    '<a href="/photo/?fbid='+n+'">Photo</a>';
}
render();
addEventListener('scroll',()=>{
 if(n<4){
   n++;
   document.querySelector('main').style.height=(1900+n*500)+'px';
   setTimeout(render,20);
 }
});
</script>
"""


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.history = History(Path(tmp.name))
        self.enterContext(patch("facebook_downloader.runlog.RUNS", self.history.output / "runs"))
        self.addCleanup(self.history.close)
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(
            headless=True, executable_path=os.environ.get("TEST_CHROMIUM")
        )
        self.addAsyncCleanup(browser.close)
        self.context = await browser.new_context()
        self.addAsyncCleanup(self.context.close)
        self.html = GRID_PAGE
        self.status = 200
        out = io.BytesIO()
        Image.new("RGB", (640, 480)).save(out, "PNG")
        self.body = out.getvalue()

        async def fixture(route):
            if route.request.resource_type == "image":
                await route.fulfill(content_type="image/png", body=self.body)
            else:
                await route.fulfill(
                    status=self.status, content_type="text/html", body=self.html
                )

        await self.context.route("**/*", fixture)

    async def test_recycled_grid_and_reused_login(self):
        await self.context.add_cookies(
            [
                {
                    "name": "c_user",
                    "value": "fixture",
                    "domain": ".facebook.com",
                    "path": "/",
                }
            ]
        )
        with patch("builtins.input", return_value="") as prompt:
            await login(self.context)
            for tab in ("reels_tab", "photos"):
                source = Media(tab, "5")
                items, reason = await collect(
                    self.context, source, self.history, delay=0.12, idle_limit=3
                )
                self.assertEqual(reason, "idle")
                self.assertEqual([i.id for i, _ in items], ["1", "2", "3", "4"])
                self.assertEqual(self.history.items(source), items)
            prompt.assert_not_called()
            self.assertEqual(len(self.context.pages), 1)

    async def test_scan_limit(self):
        records, reason = await collect(
            self.context, Media("photos", "5"), self.history, limit=2, delay=0.12
        )
        self.assertEqual(reason, "limit")
        self.assertEqual(len(records), 2)

    async def test_login_required(self):
        with patch("builtins.input", return_value=""), self.assertRaises(StopRun):
            await login(self.context, timeout=0)

    async def test_temporary_login_without_enter_and_no_reuse(self):
        async def fixture(route):
            await route.fulfill(content_type="text/html", body="<main>Home</main>")

        with patch("builtins.input") as prompt:
            for _ in range(2):
                async with session(
                    headless=True, executable_path=os.getenv("TEST_CHROMIUM")
                ) as ctx:
                    browser = ctx.browser
                    await ctx.route("**/*", fixture)
                    page = await ctx.new_page()
                    task = asyncio.create_task(login(ctx, timeout=4, interval=0.05))
                    await page.wait_for_selector("main")
                    await asyncio.sleep(0.1)
                    self.assertFalse(task.done())
                    self.assertEqual(await ctx.cookies(), [])
                    self.assertIsNone(
                        await page.evaluate("localStorage.getItem('fixture')")
                    )
                    await page.evaluate("localStorage.setItem('fixture','previous')")
                    await ctx.add_cookies(
                        [
                            {
                                "name": "c_user",
                                "value": "fixture",
                                "domain": ".facebook.com",
                                "path": "/",
                                "expires": time.time() + 3600,
                            }
                        ]
                    )
                    await task
                    self.assertEqual((await ctx.cookies())[0]["value"], "fixture")
                self.assertFalse(browser.is_connected())
            prompt.assert_not_called()

    async def test_temporary_session_closes_on_error(self):
        with self.assertRaises(StopRun):
            async with session(
                headless=True, executable_path=os.getenv("TEST_CHROMIUM")
            ) as ctx:
                browser = ctx.browser
                raise StopRun("access restricted")
        self.assertFalse(browser.is_connected())

    async def test_login_rejects_visible_password_even_with_cookie(self):
        self.html = '<main><input type="password"></main>'
        await self.context.add_cookies(
            [
                {
                    "name": "c_user",
                    "value": "fixture",
                    "domain": ".facebook.com",
                    "path": "/",
                }
            ]
        )
        with self.assertRaises(StopRun):
            await login(self.context, timeout=0)

    async def test_pause_after_slow_lazy_load(self):
        # A new tile appears shortly before the old scroll delay expires.
        self.html = """<main><div role="grid" id="tiles"><a href="/reel/1">1</a></div></main>
        <script>
        let n=1, loaded;
        window.scrollBy = () => {
          if (n===1) {
            n++;
            tiles.setAttribute('aria-busy','true');
            setTimeout(()=>{
              tiles.innerHTML='<a href="/reel/2">2</a>';
              tiles.setAttribute('aria-busy','false');
              loaded=performance.now();
            }, 800);
          } else {
            if (!loaded || performance.now()-loaded < 1000) throw Error('scrolled too early');
            tiles.innerHTML='<a href="/reel/3">3</a>';
          }
        };
        </script>"""
        records, reason = await collect(
            self.context, Media("reels_tab", "5"), self.history, limit=3
        )
        self.assertEqual(reason, "limit")
        self.assertEqual([item.id for item, _ in records], ["1", "2", "3"])

    async def test_late_tiles_precede_initial_results(self):
        for tab, url in (("photos", "/photo.php?fbid="), ("reels_tab", "/reel/")):
            self.html = f"""<main><div role="grid"><a href="{url}3">old</a></div></main>
            <script>setTimeout(() => document.querySelector('[role=grid]')
            .insertAdjacentHTML('afterbegin','<a href="{url}1">new</a>'), 80)</script>"""
            source = Media(tab, "5")
            records, _ = await collect(
                self.context, source, self.history, limit=1, delay=0.06
            )
            self.assertEqual([item.id for item, _ in records], ["1"])
            self.assertEqual(self.history.items(source), records)

    async def test_blocked(self):
        self.status = 429
        with self.assertRaises(StopRun):
            await collect(self.context, Media("reels_tab", "5"), self.history)
        self.assertFalse(self.context.pages)

    async def test_empty_grid_is_not_success(self):
        self.html = "<main>No items</main>"
        with self.assertRaisesRegex(ValueError, "No matching"):
            await collect(
                self.context,
                Media("photos", "5"),
                self.history,
                idle_limit=2,
                delay=0.02,
            )

    async def test_viewer_download(self):
        self.html = """<div role="dialog"><img src="https://static.fbcdn.net/photo.png"
        srcset="https://static.fbcdn.net/large.png 1600w" width="640"></div>"""
        response = AsyncMock()
        response.status = 200
        response.ok = True
        response.headers = {"content-type": "image/png"}
        response.body.return_value = self.body
        request = AsyncMock()
        request.get.return_value = response
        ctx = SimpleNamespace(new_page=self.context.new_page, request=request)
        output = await photo(ctx, Media("photo", "8"), "Example", self.history.output)
        self.assertEqual(output.name, "Example-640x480-8.png")
        self.assertEqual(
            request.get.call_args.args[0], "https://static.fbcdn.net/large.png"
        )
        response.dispose.assert_awaited_once()

    async def test_cli_scan_two_tabs_then_resume(self):
        await self.context.add_cookies(
            [
                {
                    "name": "c_user",
                    "value": "fixture",
                    "domain": ".facebook.com",
                    "path": "/",
                }
            ]
        )

        @asynccontextmanager
        async def local_session():
            yield self.context

        args = SimpleNamespace(limit=1, resume=False, name=None, scan_only=True)
        targets = [Media("reels_tab", "12"), Media("photos", "34")]
        with (
            patch("facebook_downloader.cli.session", local_session),
            patch("builtins.input", return_value="") as prompt,
        ):
            self.assertEqual(await run(args, targets, self.history), 0)
            prompt.assert_not_called()
            urls = [f.read_text().strip() for f in self.history.output.glob("*.txt")]
            self.assertCountEqual(
                urls, [Media("reel", "1").url, Media("photo", "1").url]
            )
            args.scan_only = False
            args.resume = True
            with (
                patch("facebook_downloader.cli.check_dependencies"),
                patch("facebook_downloader.cli.download", return_value=0) as worker,
                patch("facebook_downloader.cli.collect") as scan,
            ):
                self.assertEqual(await run(args, targets, self.history), 0)
                self.assertEqual(worker.await_count, 2)
                scan.assert_not_called()
                prompt.assert_not_called()

    async def test_full_profile_scan_download_and_resume(self):
        import contextlib

        from facebook_downloader.scanner import collect as scan

        self.html = """<main><h1>Demo</h1><div id="tiles" role="grid"></div></main>
        <script>
        let base = 0;
        function render() {
          tiles.innerHTML = Array.from({length:10}, (_,i) =>
            '<a href="/reel/'+(base+i+1)+'/">Video</a>').join('')+
            '<a href="/reel/'+(base+1)+'/">Duplicate</a>';
        }
        render();
        window.scrollBy = () => {base = Math.min(1880, base+10); render()};
        </script>"""
        source = Media("reels_tab", "91")
        args = SimpleNamespace(limit=None, resume=False, name=None, scan_only=False)

        @asynccontextmanager
        async def local_session():
            yield self.context

        async def fast_scan(*args):
            return await scan(*args, delay=0, idle_limit=2)

        def local_video(item, name, output, cookies, stop):
            file = output / (item.id + ".mp4")
            file.write_bytes(b"fixture")
            return file

        log = io.StringIO()
        with (
            contextlib.redirect_stdout(log),
            patch("facebook_downloader.cli.session", local_session),
            patch("facebook_downloader.cli.login"),
            patch("facebook_downloader.cli.check_dependencies"),
            patch(
                "facebook_downloader.cli.collect", side_effect=fast_scan
            ) as collector,
            patch("facebook_downloader.queue.reel", side_effect=local_video) as video,
        ):
            self.assertEqual(await run(args, [source], self.history), 0)
            self.assertIn("Selected=1890 Saved=1890 Skipped=0 Errors=0", log.getvalue())
            self.assertEqual(video.call_count, 1890)
            self.assertEqual(
                [int(i.id) for i, _ in self.history.items(source)], list(range(1, 1891))
            )
            args.resume = True
            (self.history.output / "Profile_91" / "Reels" / "157.mp4").unlink()
            self.assertEqual(await run(args, [source], self.history), 0)
            self.assertEqual(video.call_count, 1891)
            self.assertEqual(video.call_args.args[0].id, "157")
            self.assertEqual(await run(args, [source], self.history), 0)
            self.assertEqual(video.call_count, 1891)
            collector.assert_awaited_once()

    async def test_stop_before_recommendations_on_both_tabs(self):
        for tab, title, url, count, footer in (
            ("photos", "Ảnh", "/photo.php?fbid=", 127, "Bạn bè"),
            ("reels_tab", "Reels", "/reel/", 160, "People you may know"),
        ):
            tiles = "".join(f'<a href="{url}{i}">tile</a>' for i in range(1, count + 1))
            self.html = f"""<meta charset="utf-8"><main>
            <a href="{url}9000">cover</a><h2>{title}</h2>
            <div>{tiles}</div>
            <h2>{footer}</h2><a href="{url}9001">friend</a>
            <div role="heading">Những người bạn có thể biết</div>
            <a href="{url}9002">suggestion</a>
            <h2>Reels</h2><a href="{url}9003">thumbnail</a>
            <div style="height:9000px"></div></main>
            <script>window.scrollBy = () => {{throw Error('entered footer')}}</script>"""
            source = Media(tab, "71")
            records, reason = await collect(
                self.context, source, self.history, delay=0.01, idle_limit=2
            )
            self.assertEqual(reason, "grid-end")
            self.assertEqual([int(i.id) for i, _ in records], list(range(1, count + 1)))
            self.assertEqual(self.history.items(source), records)

    async def test_grid_excludes_sibling_without_heading(self):
        self.html = """<main><div role="grid"><a href="/photo/?fbid=7">Photo</a></div>
            <div><a href="/photo/?fbid=99">Suggestion</a></div></main>"""
        items, reason = await collect(
            self.context, Media("photos", "72"), self.history, delay=0.01, idle_limit=2
        )
        # An unlabeled sibling is not evidence that the gallery ended.
        self.assertEqual(reason, "idle")
        self.assertEqual([i.id for i, _ in items], ["7"])

    async def test_no_gallery_does_not_collect_suggestions(self):
        self.html = """<main><h2>Friends</h2><div role="grid">
            <a href="/photo/?fbid=99">Suggestion</a></div></main>"""
        with self.assertRaisesRegex(ValueError, "No matching"):
            await collect(
                self.context,
                Media("photos", "73"),
                self.history,
                delay=0.01,
                idle_limit=2,
            )

    async def test_wait_for_last_tile_before_footer(self):
        self.html = """<main><h2>Photos</h2><div role="grid" id="tiles">
        <a href="/photo/?fbid=1">one</a></div>
        <h2>Friends</h2><a href="/photo/?fbid=99">friend</a></main>
        <script>
        setTimeout(()=>tiles.insertAdjacentHTML('beforeend',
          '<a href="/photo/?fbid=2">two</a>'),150);
        </script>"""
        records, reason = await collect(
            self.context, Media("photos", "74"), self.history, delay=0.03, idle_limit=6
        )
        self.assertEqual(reason, "grid-end")
        self.assertEqual([i.id for i, _ in records], ["1", "2"])

    async def test_batches_in_same_gallery_across_both_tabs(self):
        for tab, title, path in (("photos", "Photos", "/photo/?fbid="),
                                 ("reels_tab", "Reels", "/reel/")):
            for role in ('role="grid"', 'role="tabpanel"', ''):
                with self.subTest(tab=tab, role=role):
                    self.html = f"""<main><h2>{title}</h2><div {role}>
                    <section><a href="{path}5">one</a></section>
                    <section><a href="{path}6">two</a></section>
                    </div></main>"""
                    source = Media(tab, "75")
                    rows, reason = await collect(
                        self.context, source, self.history, delay=.02, idle_limit=2
                    )
                    self.assertEqual([item.id for item, _ in rows], ["5", "6"])
                    self.assertEqual(self.history.items(source), rows)
                    self.assertEqual(reason, "idle")

    async def test_scroll_last_row_in_view_triggers_next_batch(self):
        self.html = """<main><div role="grid" id="tiles">
        <a style="display:block;height:95vh" href="/reel/1">one</a></div>
        <h2>Friends</h2><a href="/reel/99">friend</a><div style="height:80vh"></div>
        </main><script>
        addEventListener('scroll', () => tiles.insertAdjacentHTML('beforeend',
          '<a href="/reel/2">two</a>'), {once:true});
        </script>"""
        rows, reason = await collect(
            self.context, Media("reels_tab", "78"), self.history, delay=.04, idle_limit=2
        )
        self.assertEqual([item.id for item, _ in rows], ["1", "2"])
        self.assertEqual(reason, "grid-end")

    async def test_sibling_loader_before_suggestions(self):
        self.html = """<main><h2>Reels</h2><div role="grid" id="tiles">
        <section><a href="/reel/1">one</a></section></div>
        <div role="progressbar" id="loader">loading</div>
        <h2>Suggested</h2><a href="/reel/99">other</a></main>
        <script>
        setTimeout(() => {
          tiles.insertAdjacentHTML('beforeend',
            '<section><h3>December</h3><a href="/reel/2">two</a></section>');
          loader.remove();
        }, 700);
        </script>"""
        rows, reason = await collect(
            self.context, Media("reels_tab", "76"), self.history, delay=.04, idle_limit=3
        )
        self.assertEqual([item.id for item, _ in rows], ["1", "2"])
        self.assertEqual(reason, "grid-end")

    async def test_scroll_through_large_grid_before_footer(self):
        self.html = """<main><div role="grid" id="tiles">
        <a style="display:block;height:9000px" href="/reel/1">one</a>
        </div><h2>Friends</h2><a href="/reel/99">friend</a></main>
        <script>
        addEventListener('scroll', () => {
          if (scrollY > 7400 && tiles.children.length === 1)
            tiles.insertAdjacentHTML('beforeend','<a href="/reel/2">two</a>');
        });
        </script>"""
        rows, reason = await collect(
            self.context, Media("reels_tab", "77"), self.history, delay=.03, idle_limit=2
        )
        self.assertEqual([item.id for item, _ in rows], ["1", "2"])
        self.assertEqual(reason, "grid-end")

    def photo_context(self):
        response = AsyncMock()
        response.status = 200
        response.ok = True
        response.headers = {"content-type": "image/png"}
        response.body.return_value = self.body
        request = AsyncMock()
        request.get.return_value = response
        return SimpleNamespace(new_page=self.context.new_page, request=request)

    async def test_late_photo_replaces_unrelated_candidate(self):
        for index, root in enumerate(('main', 'div role="dialog"')):
            with self.subTest(root=root):
                self.html = f"""<{root} id="viewer">
                <img width="300" src="https://pic.fbcdn.net/other.png">
                <script>setTimeout(() => viewer.insertAdjacentHTML('beforeend',
                '<img data-fbid="5" width="220" src="https://pic.fbcdn.net/target.png">'),
                1200)</script>"""
                ctx = self.photo_context()
                path = await photo(ctx, Media("photo", "5"), f"demo{index}", self.history.output)
                self.assertTrue(path.is_file())
                ctx.request.get.assert_awaited_once()
                self.assertEqual(ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/target.png")

    async def test_unidentified_main_image_is_never_requested(self):
        self.html = '<main><img width=500 src="https://pic.fbcdn.net/other.png"></main>'
        ctx = self.photo_context()
        with self.assertRaises(TemporaryFailure):
            await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        ctx.request.get.assert_not_awaited()

    async def test_standalone_viewer_with_matching_metadata(self):
        self.html = """<meta property="og:url" content="https://www.facebook.com/photo/?fbid=5">
        <meta property="og:image" content="https://pic.fbcdn.net/target.png">
        <main><img width=500 src="https://pic.fbcdn.net/other.png">
        <img width=300 src="https://pic.fbcdn.net/target.png"></main>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/target.png")

    async def test_viewer_changes_during_direct_request(self):
        self.html = '<main><img data-fbid="5" width=300 src="https://pic.fbcdn.net/a.png"></main>'
        ctx = self.photo_context()

        async def change_viewer():
            await self.context.pages[0].evaluate(
                """document.querySelector('img').dataset.fbid = '6'"""
            )
            return self.body

        ctx.request.get.return_value.body.side_effect = change_viewer
        with self.assertRaisesRegex(TemporaryFailure, "changed"):
            await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertFalse(list(self.history.output.glob("*.png")))

    async def test_photo_cdn_id_without_open_graph(self):
        item = Media("photo", "12345678901234567")
        target = f"https://scontent.xx.fbcdn.net/v/t39.1/100_{item.id}_200_n.jpg?size=large"
        self.html = f"""<main>
          <img width=300 src="{target}">
          <img width=600 src="https://pic.fbcdn.net/100_9{item.id}_200_n.jpg">
        </main>"""
        ctx = self.photo_context()
        path = await photo(ctx, item, "demo", self.history.output)
        self.assertTrue(path.is_file())
        ctx.request.get.assert_awaited_once()
        self.assertEqual(ctx.request.get.await_args.args[0], target)

    async def test_photo_standalone_viewer_outside_main(self):
        self.html = """<main><img width=500 src="https://pic.fbcdn.net/other.png"></main>
        <img data-imgperflogname="media_viewer_image" width=300
             src="https://pic.fbcdn.net/target.png">"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/target.png")

    async def test_photo_metadata_allows_different_cdn_signatures(self):
        self.html = """<link rel="canonical" href="https://m.facebook.com/demo/photos/a.1/5/">
        <meta property="og:image" content="https://pic.fbcdn.net/path/target.jpg?sig=preview">
        <main><img width=500 src="https://pic.fbcdn.net/path/target.jpg?sig=full">
        <img width=500 src="https://pic.fbcdn.net/other/target.jpg?sig=full"></main>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(
            ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/path/target.jpg?sig=full"
        )

    async def test_photo_self_link_excludes_grid_and_other_ids(self):
        self.html = """<main>
        <div role="grid"><a href="/photo?fbid=5">
            <img width=300 src="https://pic.fbcdn.net/thumbnail.jpg"></a></div>
        <a href="/photo?fbid=55"><img width=500 src="https://pic.fbcdn.net/other.png"></a>
        <a href="/photo/?fbid=5"><img width=300 src="https://pic.fbcdn.net/target.png"></a>
        </main>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/target.png")

    async def test_photo_rejects_conflicts_before_download(self):
        marker = '<img data-imgperflogname="media_viewer_image" width=300'
        cases = [
            ("conflicting photo ID", f'{marker} data-fbid="55" src="https://pic.fbcdn.net/1_5_2_n.jpg">'),
            ("multiple matching photos", (f'{marker} src="https://pic.fbcdn.net/a.png">'
             f'{marker} src="https://pic.fbcdn.net/b.png">')),
            ("page ID mismatch", ('<script>history.replaceState({}, "", "/photo/?fbid=6")</script>'
             '<img data-fbid="5" width=300 src="https://pic.fbcdn.net/target.png">')),
            ("metadata ID mismatch", ('<meta property="og:url" content="/photo/?fbid=55">'
             f'{marker} src="https://pic.fbcdn.net/target.png">')),
        ]
        for reason, html in cases:
            with self.subTest(reason=reason):
                self.html = f"<main>{html}</main>"
                ctx = self.photo_context()
                with self.assertRaisesRegex(TemporaryFailure, reason):
                    await photo(ctx, Media("photo", "5"), "demo", self.history.output)
                ctx.request.get.assert_not_awaited()

    async def test_photo_type3_viewer_ignores_unrelated_filename_numbers(self):
        target = "https://pic.fbcdn.net/1_55_2_n.jpg"
        self.html = f"""<main>
        <img data-fbid="77" width=450 src="https://pic.fbcdn.net/9_5_4_n.jpg">
        <img data-imgperflogname="media_viewer_image" width=300 src="{target}">
        </main>"""
        ctx = self.photo_context()
        addresses = []
        self.context.on("request", lambda req: addresses.append(req.url) if req.is_navigation_request() else None)
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(addresses, ["https://www.facebook.com/photo.php?fbid=5&type=3"])
        ctx.request.get.assert_awaited_once()
        self.assertEqual(ctx.request.get.await_args.args[0], target)

    async def test_photo_explicit_id_overrides_numeric_filename(self):
        target = "https://pic.fbcdn.net/1_66_2_n.jpg"
        self.html = f"""<main>
        <img width=420 src="https://pic.fbcdn.net/3_5_4_n.jpg">
        <img width=300 data-fbid="5" src="{target}">
        </main>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(ctx.request.get.await_args.args[0], target)

    async def test_photo_metadata_survives_unrelated_tagged_image(self):
        target = "https://pic.fbcdn.net/10_66_22_n.jpg"
        self.html = f"""<meta property="og:url" content="/photo.php?fbid=5&amp;type=3">
        <meta property="og:image" content="{target}?preview">
        <main><img width=300 src="{target}?full">
        <img width=500 data-fbid="77" src="https://pic.fbcdn.net/other.jpg"></main>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        self.assertEqual(ctx.request.get.await_args.args[0], target + "?full")

    async def test_photo_exact_record_matches_only_visible_source(self):
        self.html = """<main>
        <img width=500 src="https://pic.fbcdn.net/other.jpg">
        <img width=300 src="https://pic.fbcdn.net/1_66_2_n.jpg?full"></main>
        <script type="application/json">{"data":[
          {"__typename":"Photo","id":"55","image":{"uri":"https://pic.fbcdn.net/other.jpg"}},
          {"__typename":"User","id":"5","image":{"uri":"https://pic.fbcdn.net/other.jpg"}},
          {"__typename":"Photo","id":"5","image":{"uri":"https://pic.fbcdn.net/1_66_2_n.jpg?thumb"}}
        ]}</script>"""
        ctx = self.photo_context()
        await photo(ctx, Media("photo", "5"), "demo", self.history.output)
        ctx.request.get.assert_awaited_once()
        self.assertEqual(ctx.request.get.await_args.args[0], "https://pic.fbcdn.net/1_66_2_n.jpg?full")
