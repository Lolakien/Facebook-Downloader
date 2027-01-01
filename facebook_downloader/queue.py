"""Sequential downloads and retries for one source at a time."""

import asyncio
import heapq
import threading
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from .browser import StopRun, guard
from .events import checkpoint, report
from .media import ReelDenied, TemporaryFailure, finish_transfer, photo, reel
from .model import ROOT
from .runlog import RunLog


def brief(exc):
    if type(exc) in (ValueError, TemporaryFailure, ReelDenied):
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
    if isinstance(exc, (TemporaryFailure, BrowserTimeout, TimeoutError, ConnectionError)):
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


async def download(context, history, jobs, *, source, skipped=(), scan_status="unknown"):
    with RunLog(source, jobs, skipped, scan_status) as log:
        return await _process(context, history, jobs, source, log)


async def _process(context, history, jobs, source, log):
    pending = deque(enumerate(jobs))
    retries = []
    loop = asyncio.get_running_loop()
    if not jobs:
        return 0
    output = history.destination(source)
    is_video = jobs[0][0].kind == "reel"
    guard(context)
    cookies = await context.cookies([ROOT, "https://m.facebook.com"]) if is_video else []
    stop = threading.Event()
    completed = denials = 0

    try:
        while pending or retries:
            # Claim a due retry, otherwise keep processing new items.
            if retries and (not pending or retries[0][0] <= loop.time()):
                due, index, attempt, item, name = heapq.heappop(retries)
                remaining = due - loop.time()
                if remaining > 0:
                    await asyncio.sleep(remaining)
            else:
                index, (item, name) = pending.popleft()
                attempt = 0
            path = None
            try:
                await checkpoint()
                report("item", item, "Downloading")
                print(f"Start {item.kind} {item.id}", flush=True)
                guard(context)
                path = history.recover(source, item)
                if path is None:
                    with TemporaryDirectory(prefix=".partial-", dir=output) as temp:
                        if is_video:
                            staged = await finish_transfer(
                                reel, item, name, Path(temp), cookies, stop, stop=stop
                            )
                        else:
                            staged = await photo(context, item, name, Path(temp))
                        guard(context)
                        path = history.install(source, item, staged)
                denials = 0
                log.record(item, "SAVED")
                report("item", item, "Completed", path)
                completed += 1
                print(f"OK {item.id} ({path.suffix[1:]})", flush=True)
                if asyncio.current_task().cancelling():
                    raise asyncio.CancelledError
            except StopRun:
                raise
            except Exception as exc:  # Isolate item failures, never log signed URLs.
                if asyncio.current_task().cancelling():
                    raise asyncio.CancelledError from None
                if isinstance(exc, BrowserError) and (
                    context.browser is None or not context.browser.is_connected()
                ):
                    raise StopRun("Browser disconnected.") from exc
                denials = denials + 1 if isinstance(exc, ReelDenied) else 0
                if denials >= 3:
                    raise StopRun("Repeated Reel HTTP 403. Check access.") from None
                reason = brief(exc)
                if path is None and retryable(exc) and attempt < len(RETRY_DELAYS):
                    report("item", item, "Retry", reason)
                    delay = RETRY_DELAYS[attempt]
                    heapq.heappush(
                        retries, (loop.time() + delay, index, attempt + 1, item, name)
                    )
                    print(
                        f"Retry {item.id} {attempt + 1}/{len(RETRY_DELAYS)} in {delay}s: {reason}",
                        flush=True,
                    )
                else:
                    history.failed(source, item)
                    log.record(item, "FAILED", reason)
                    report("item", item, "Failed", reason)
                    print(f"Failed {item.id}: {reason}", flush=True)
    finally:
        stop.set()
    return len(jobs) - completed
