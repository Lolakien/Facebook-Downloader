"""Bounded download workers and retries for one source at a time."""

import asyncio
import heapq
import threading
from collections import deque

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from .browser import StopRun
from .events import report
from .media import TemporaryFailure, photo, reel
from .model import ROOT


def brief(exc):
    if type(exc) in (ValueError, TemporaryFailure):
        reason = str(exc)
        if reason.startswith(
            (
                "Reel ",
                "yt-dlp ",
                "No matching ",
                "No saved scan ",
                "Unexpected video",
                "Missing or ambiguous",
                "Cannot confirm",
                "No valid direct",
                "Invalid video",
                "HTTP ",
                "Unsupported image",
            )
        ):
            return reason
    return type(exc).__name__


RETRY_DELAYS = (2, 5, 10)


def retryable(exc):
    if isinstance(
        exc, (TemporaryFailure, BrowserTimeout, TimeoutError, ConnectionError)
    ):
        return True
    if isinstance(exc, BrowserError):
        return any(
            code in str(exc)
            for code in (
                "ERR_TIMED_OUT",
                "ERR_CONNECTION_RESET",
                "ERR_CONNECTION_CLOSED",
                "ERR_NETWORK_CHANGED",
                "ECONNRESET",
                "ETIMEDOUT",
            )
        )
    return False


async def download(context, history, jobs, *, source):
    pending = deque(enumerate(jobs))
    retries = []
    loop = asyncio.get_running_loop()
    halted = asyncio.Event()
    if not jobs:
        return 0
    output = history.destination(source)
    is_video = jobs[0][0].kind == "reel"
    cookies = (
        await context.cookies([ROOT, "https://m.facebook.com"]) if is_video else []
    )
    stop = threading.Event()
    errors = []
    completed = 0

    def halt(error):
        if not stop.is_set():
            errors.append(error)
        stop.set()
        halted.set()

    async def worker():
        nonlocal completed
        while not stop.is_set() and (pending or retries):
            # Claim a due retry, otherwise keep processing new items.
            if retries and (not pending or retries[0][0] <= loop.time()):
                due, index, attempt, item, name = heapq.heappop(retries)
                remaining = due - loop.time()
                if remaining > 0:
                    try:
                        await asyncio.wait_for(halted.wait(), remaining)
                        return
                    except TimeoutError:
                        if stop.is_set():
                            return
            else:
                index, (item, name) = pending.popleft()
                attempt = 0
            path = None
            try:
                report("item", item, "Downloading")
                print(f"Start {item.kind} {item.id}", flush=True)
                if is_video:
                    path = await asyncio.to_thread(
                        reel, item, name, output, cookies, stop
                    )
                else:
                    path = await photo(context, item, name, output)
                history.finish(source, item, path)
                report("item", item, "Completed", path)
                completed += 1
                print(
                    f"OK {item.id} ({path.suffix[1:]}, {path.stat().st_size:,} bytes)",
                    flush=True,
                )
            except StopRun as exc:
                halt(exc)
            except Exception as exc:  # noqa: BLE001 - isolate item failures, never log signed URLs.
                if stop.is_set():
                    return
                if isinstance(exc, BrowserError) and (
                    context.browser is None or not context.browser.is_connected()
                ):
                    halt(StopRun("Browser disconnected."))
                elif path is None and retryable(exc) and attempt < len(RETRY_DELAYS):
                    report("item", item, "Retry", brief(exc))
                    delay = RETRY_DELAYS[attempt]
                    heapq.heappush(
                        retries, (loop.time() + delay, index, attempt + 1, item, name)
                    )
                    print(
                        f"Retry {item.id} {attempt + 1}/{len(RETRY_DELAYS)} in {delay}s: {brief(exc)}",
                        flush=True,
                    )
                else:
                    history.failed(source, item)
                    report("item", item, "Failed", brief(exc))
                    print(f"Failed {item.id}: {brief(exc)}", flush=True)

    try:
        await asyncio.gather(
            *(worker() for _ in range(min(len(jobs), 3 if is_video else 1)))
        )
    finally:
        stop.set()
    if errors:
        raise errors[0]
    return len(jobs) - completed
