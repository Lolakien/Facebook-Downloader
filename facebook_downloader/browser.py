"""One temporary Chromium session per command with manual sign-in."""

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright

from .model import HOSTS, ROOT


class StopRun(Exception):
    """A shared access problem should stop the queue."""


@asynccontextmanager
async def session(*, headless=False, executable_path=None):
    """Share an isolated, nonpersistent context for the current batch only."""
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(
                headless=headless, executable_path=executable_path
            )
        except BrowserError as exc:
            raise StopRun("Cannot open Chromium. Check the Chromium installation.") from exc
        try:
            context = await browser.new_context(viewport={"width": 1360, "height": 900})
            try:
                yield context
            finally:
                await context.close()
        finally:
            await browser.close()


class MissingDependency(ValueError):
    """Local setup failure that leaves the session usable."""


def watch_access(page, *, signing_in=False):
    """Keep access warnings across temporary tabs, including during lazy loading."""
    context = page.context

    def observe(response):
        host = urlsplit(response.url).hostname or ""
        if not (host == "facebook.com" or host.endswith(".facebook.com")):
            return
        if response.status == 429 or (
            not signing_in
            and response.request.resource_type in ("xhr", "fetch")
            and response.status in (401, 403)
        ):
            context._fb_access_error = f"Facebook HTTP {response.status}. Check access."

    page.on("response", observe)


def guard(context):
    reason = getattr(context, "_fb_access_error", None)
    if isinstance(reason, str):
        raise StopRun(reason)


def needs_login(url):
    p = urlsplit(url)
    return p.hostname not in HOSTS or p.path.startswith(
        ("/login", "/checkpoint", "/two_step_verification", "/recover", "/two_factor")
    )


async def check_access(page, response=None):
    guard(page.context)
    if response is not None:
        if response.status in (401, 403, 429):
            raise StopRun(f"Facebook HTTP {response.status}. Stop and check access.")
        if response.status >= 400:
            raise ValueError(f"HTTP {response.status}")
    if needs_login(page.url) or await page.locator('input[type="password"]:visible').count():
        raise StopRun("Login or verification required. Restart to sign in.")
    warning = page.locator(
        '[role="alert"]:visible, [role="dialog"]:visible h2, main h1:visible'
    )
    for line in await warning.all_inner_texts():
        if (
            line.strip()
            .lower()
            .startswith(
                (
                    "we limit how often",
                    "we suspect automated",
                    "you’re temporarily blocked",
                    "you're temporarily blocked",
                    "chúng tôi giới hạn",
                    "bạn tạm thời bị chặn",
                )
            )
        ):
            raise StopRun("Facebook limited access. Check the account before restarting.")
    guard(page.context)


async def login(context, *, timeout=600, interval=0.5):
    page = context.pages[0] if context.pages else await context.new_page()
    watch_access(page, signing_in=True)
    response = await page.goto(ROOT, wait_until="domcontentloaded")
    if response and response.status >= 400 and response.status != 401:
        raise StopRun(f"Facebook HTTP {response.status}. Check access before retrying.")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    print(
        "Sign in manually in this temporary Chromium window. "
        "The command will continue automatically after sign-in.",
        flush=True,
    )
    while True:
        guard(context)
        if page.is_closed():
            raise StopRun("Sign-in window closed.")
        try:
            if (
                not needs_login(page.url)
                and any(
                    c["name"] == "c_user" and c["value"] for c in await context.cookies(ROOT)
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
        await asyncio.sleep(interval)
