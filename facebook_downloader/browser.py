"""Dedicated local Chromium profile and access checks."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright

from .model import HOSTS, ROOT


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
