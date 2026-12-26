"""One isolated browser context per run. No persistent profile or storage export."""

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from .model import HOSTS, ROOT, TABS, parse_link, target_url


class StopRun(Exception):
    """A shared access problem should stop the queue."""


@asynccontextmanager
async def session():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        try:
            context = await browser.new_context(viewport={"width": 1360, "height": 900})
            try:
                yield context
            finally:
                await context.close()
        finally:
            await browser.close()


async def check_access(page, response=None):
    if response is not None:
        if response.status in (401, 403, 429):
            raise StopRun(f"Facebook HTTP {response.status}. Stop and check access.")
        if response.status >= 400:
            raise ValueError(f"HTTP {response.status}")
    p = urlsplit(page.url)
    if p.hostname not in HOSTS or p.path.startswith(
        ("/login", "/checkpoint", "/two_step_verification", "/recover")
    ):
        raise StopRun("Login or verification required. Restart after checking access.")
    if await page.locator('input[type="password"]:visible').count():
        raise StopRun("Login required. Run again to start a fresh session.")


async def login(context):
    page = await context.new_page()
    await page.goto(ROOT, wait_until="domcontentloaded")
    await asyncio.to_thread(
        input,
        "Sign in manually in Chromium. When the home page is ready, press Enter here... ",
    )
    await check_access(page)
    if not any(c["name"] == "c_user" for c in await context.cookies(ROOT)):
        raise StopRun(
            "No active Facebook login detected. Complete sign-in before pressing Enter."
        )
    if not await page.locator(
        '[role="navigation"]:visible, [role="main"]:visible, main:visible'
    ).count():
        raise StopRun(
            "Could not confirm the Facebook page. Wait for the home page before pressing Enter."
        )
    print("Browser ready. Keep this window open until the command exits.")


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
        while True:
            await check_access(page)
            snapshot = await page.evaluate(GRID)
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
    finally:
        await page.close()
