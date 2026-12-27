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


# Keep only links inside the current tab's main content. Capture each viewport
# before scrolling because React may recycle the same grid nodes.
GRID = r"""() => {
    const root = document.querySelector('[role="main"],main');
    if (!root) return {links: [], busy:true, title:''};
    const links = Array.from(root.querySelectorAll('a[href]'))
        .filter(a => !a.closest('[role="navigation"],[role="complementary"],[role="dialog"],header'))
        .map(a => a.href);
    return {links, busy:!!root.querySelector('[role="progressbar"],[aria-busy="true"]'),
            title:root.querySelector('h1')?.innerText?.split('\n')[0] || ''};
}"""
SCROLL = r"""() => {
    const doc = document.scrollingElement;
    const atEnd = doc.scrollTop + innerHeight >= doc.scrollHeight - 5;
    window.scrollBy(0, Math.floor(innerHeight * 0.8));
    return atEnd;
}"""


async def initial_grid(page, kind, limit, delay):
    """Let late tiles settle before committing the first IDs to history."""
    previous = None
    stable = 0
    for attempt in range(13):
        await check_access(page)
        snapshot = await page.evaluate(GRID)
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
        snapshot = await initial_grid(page, TABS[source.kind], limit, delay)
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
            at_end = await page.evaluate(SCROLL)
            idle = idle + 1 if at_end and not fresh and not snapshot["busy"] else 0
            stalled = 0 if fresh else stalled + 1
            if idle >= idle_limit or stalled >= 5 * idle_limit:
                if not seen:
                    raise ValueError(
                        "No matching links in the main grid. Check tab, login and visibility."
                    )
                return list(seen.items()), "idle" if idle >= idle_limit else "stalled"
            await asyncio.sleep(delay)
            await check_access(page)
            snapshot = await page.evaluate(GRID)
    finally:
        await page.close()
