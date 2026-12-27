"""Dedicated local Chromium profile and Facebook tab collection."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright

from .model import HOSTS, ROOT, TABS, parse_link, target_url


class StopRun(Exception):
    """A shared access problem should stop the queue."""


def profile_path():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "FacebookDownloader" / "Chromium"


@asynccontextmanager
async def session(*, headless=False, executable_path=None):
    profile = profile_path()
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    async with async_playwright() as pw:
        try:
            context = await pw.chromium.launch_persistent_context(
                profile,
                headless=headless,
                executable_path=executable_path,
                viewport={"width": 1360, "height": 900},
            )
        except BrowserError as exc:
            raise StopRun(
                "Cannot open Chromium. Close other downloader instances and "
                "check the Chromium installation and profile permissions."
            ) from exc
        try:
            yield context
        finally:
            await context.close()


def needs_login(url):
    p = urlsplit(url)
    return p.hostname not in HOSTS or p.path.startswith(
        ("/login", "/checkpoint", "/two_step_verification", "/recover", "/two_factor")
    )


async def check_access(page, response=None):
    if response is not None:
        if response.status in (401, 403, 429):
            raise StopRun(f"Facebook HTTP {response.status}. Stop and check access.")
        if response.status >= 400:
            raise ValueError(f"HTTP {response.status}")
    if (
        needs_login(page.url)
        or await page.locator('input[type="password"]:visible').count()
    ):
        raise StopRun("Login or verification required. Restart to sign in.")


async def login(context, *, timeout=600, interval=0.5):
    page = context.pages[0] if context.pages else await context.new_page()
    response = await page.goto(ROOT, wait_until="domcontentloaded")
    if response and response.status >= 400 and response.status != 401:
        raise StopRun(f"Facebook HTTP {response.status}. Check access before retrying.")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    announced = False
    while True:
        if page.is_closed():
            raise StopRun("Sign-in window closed.")
        try:
            if (
                not needs_login(page.url)
                and any(
                    c["name"] == "c_user" and c["value"]
                    for c in await context.cookies(ROOT)
                )
                and await page.locator(
                    '[role="navigation"]:visible, [role="main"]:visible, main:visible'
                ).count()
                and not await page.locator('input[type="password"]:visible').count()
                and not needs_login(page.url)
            ):
                print("Browser ready. Keep this window open until the command exits.")
                return
        except BrowserError as exc:
            if "Execution context was destroyed" not in str(exc):
                raise
        if loop.time() >= deadline:
            raise StopRun("Sign-in timed out. Run again to continue.")
        if not announced:
            print(
                "Complete sign-in or verification in Chromium if requested. "
                "Downloads will start automatically.",
                flush=True,
            )
            announced = True
        await asyncio.sleep(interval)


# Re-evaluate the tab on every pass because React can replace its grid nodes.
GRID = r"""kind => {
    const root = document.querySelector('[role="main"],main');
    const empty = {links: [], busy:false, title:'', boundary:false, bottom:0};
    if (!root) return empty;
    const excluded = '[role="navigation"],[role="complementary"],[role="dialog"],header,aside,footer,[hidden],[aria-hidden="true"],[role="banner"]';
    const visible = n => !n.closest(excluded) && n.getClientRects().length > 0;
    const label = n => (n.getAttribute('aria-label') || n.innerText || '')
        .trim().toLowerCase().replace(/\s+/g,' ');
    const photo = kind === 'photo';
    const target = photo ? /^(?:photos?|ảnh|hình ảnh|tất cả ảnh|all photos)(?:$|\s|[(:])/ :
        /^(?:reels?|thước phim|video reels)(?:$|\s|[(:])/;
    const other = photo ? /^(?:reels?|thước phim|video|videos)(?:$|\s|[(:])/ :
        /^(?:photos?|ảnh|hình ảnh)(?:$|\s|[(:])/;
    const suggested = /^(?:friends|mutual friends|people you may know|suggested|recommended|more reels|related reels|you may also like|explore|discover|bạn bè|bạn chung|những người bạn có thể quen biết|những người bạn có thể biết|có thể bạn quen|người bạn có thể biết|những người bạn có thể quen|gợi ý|đề xuất|có thể bạn thích|khám phá|reels khác|reels gợi ý|thước phim khác)(?:$|\s|[(:])/;
    const after = (node, ref) => !!(ref.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
    const headings = [...root.querySelectorAll('h2,h3,h4,[role="heading"]:not(h1),[role="region"][aria-label],section[aria-label],[role="grid"][aria-label],[role="tabpanel"][aria-label]')]
        .filter(n => visible(n) && !n.closest('a,[role="tablist"]'));
    const start = headings.find(n => target.test(label(n)) && !suggested.test(label(n)));
    const headingBreak = n => n.matches('h2,h3,[role="heading"]') &&
        !target.test(label(n)) && !n.closest('[role="gridcell"]');
    const end = headings.find(n => (!start || after(n,start)) &&
        (suggested.test(label(n)) || other.test(label(n))));
    const matches = a => {
        let u;
        try { u = new URL(a.href); } catch { return false; }
        if (!['facebook.com','www.facebook.com','m.facebook.com'].includes(u.hostname)) return false;
        return photo ? (/^\/photo(?:\.php)?\/?$/.test(u.pathname) && u.searchParams.has('fbid')) ||
            /^\/[^/]+\/photos\/(?:[^/]+\/)?\d+\/?$/.test(u.pathname) :
            /^\/reels?\/\d+\/?$/.test(u.pathname);
    };
    const candidates = [...root.querySelectorAll('a[href]')].filter(a =>
        visible(a) && matches(a) && (!start || after(a,start)) &&
        (!end || after(end,a)) && !a.closest('[role="article"],article,[role="feed"]'));
    if (!candidates.length) return empty;
    const first = candidates[0];
    if (!start && !first.closest('[role="grid"],[role="tabpanel"]')) return empty;
    const nextHeading = headings.find(n => after(n,first) && headingBreak(n));
    let grid = first.closest('[role="grid"],[role="tabpanel"],section,[role="region"]');
    if (!grid || !root.contains(grid)) {
        if (!start) return empty;
        // Facebook also renders plain div grids. Find the smallest wrapper
        // containing the tab heading and its first tile.
        grid = start;
        while (grid !== root && !grid.contains(first)) grid = grid.parentElement;
    }
    const gridLabel = (grid.getAttribute('aria-label') || '').trim().toLowerCase();
    if (suggested.test(gridLabel) || other.test(gridLabel)) return empty;
    if (grid === root) {
        // A heading can be a sibling of the actual gallery.
        let group = first;
        while (group.parentElement !== root && !group.parentElement.contains(start))
            group = group.parentElement;
        if (group === first && !nextHeading && !end) return empty;
        if (group !== first) grid = group;
    }
    const tiles = candidates.filter(a => grid.contains(a) && (!nextHeading || after(nextHeading,a)));
    const next = candidates.find(a => !grid.contains(a) && after(a,grid));
    const boundary = !!(end || next || nextHeading);
    const bottom = Math.max(...tiles.map(a => a.getBoundingClientRect().bottom));
    const busy = grid.matches('[aria-busy="true"]') || [...grid.querySelectorAll('[role="progressbar"],[aria-busy="true"]')]
        .some(n => visible(n) && (!end || after(end,n)) && (!nextHeading || after(nextHeading,n)));
    return {links:tiles.map(a=>a.href), busy, bottom, boundary,
            title:root.querySelector('h1')?.innerText?.split('\n')[0] || ''};
}"""
SCROLL = r"""({bottom,boundary}) => {
    const doc = document.scrollingElement;
    const atEnd = doc.scrollTop + innerHeight >= doc.scrollHeight - 5;
    const step = Math.floor(innerHeight * 0.8);
    if (boundary && bottom <= innerHeight + 5) return true;
    window.scrollBy(0, boundary ? Math.min(step, Math.ceil(bottom-innerHeight)) : step);
    return atEnd;
}"""


async def initial_grid(page, kind, limit, delay):
    """Let late tiles settle before committing the first IDs to history."""
    previous = None
    stable = 0
    for attempt in range(13):
        await check_access(page)
        snapshot = await page.evaluate(GRID, kind)
        ids = dict.fromkeys(
            item
            for link in snapshot["links"]
            if (item := parse_link(link)) and item.kind == kind
        )
        current = tuple(ids)[:limit]
        stable = stable + 1 if current and current == previous else 0
        if stable >= 4 and not snapshot["busy"]:
            break
        previous = current
        if attempt < 12:
            await asyncio.sleep(min(delay, 0.25))
    return snapshot


async def collect(
    context, source, history, limit=None, name=None, *, delay=1.0, idle_limit=6
):
    if source.kind not in TABS:
        history.add(source, name or "Facebook", [source])
        return [(source, name)], "single"
    page = await context.new_page()
    seen = {}
    idle = stalled = 0
    try:
        response = await page.goto(target_url(source), wait_until="domcontentloaded")
        await check_access(page, response)
        await page.locator('[role="main"],main').first.wait_for(timeout=20000)
        kind = TABS[source.kind]
        snapshot = await initial_grid(page, kind, limit, delay)
        while True:
            title = name or snapshot["title"] or f"Profile_{source.id}"
            fresh = []
            for link in snapshot["links"]:
                item = parse_link(link)
                if item and item.kind == TABS[source.kind] and item not in seen:
                    seen[item] = title
                    fresh.append(item)
                    if limit and len(seen) >= limit:
                        break
            if fresh:
                history.add(source, title, fresh)
                print(f"{source.kind}: {len(seen)} unique (+{len(fresh)})", flush=True)
            if limit and len(seen) >= limit:
                return list(seen.items()), "limit"
            at_end = (
                await page.evaluate(
                    SCROLL,
                    {"bottom": snapshot["bottom"], "boundary": snapshot["boundary"]},
                )
                if snapshot["links"] and (fresh or snapshot["bottom"] >= 0)
                else True
            )
            idle = idle + 1 if at_end and not fresh and not snapshot["busy"] else 0
            stalled = 0 if fresh else stalled + 1
            if idle >= idle_limit or stalled >= 5 * idle_limit:
                if not seen:
                    raise ValueError(
                        "No matching links in the main grid. Check tab, login and visibility."
                    )
                if idle >= idle_limit and snapshot["boundary"]:
                    return list(seen.items()), "grid-end"
                return list(seen.items()), "idle" if idle >= idle_limit else "stalled"
            await asyncio.sleep(delay)
            await check_access(page)
            snapshot = await page.evaluate(GRID, kind)
    finally:
        await page.close()
