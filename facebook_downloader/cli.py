"""Command-line orchestration. All database writes happen on the event loop."""

import argparse
import asyncio
import heapq
import sqlite3
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from .browser import StopRun, collect, login, session
from .media import TemporaryFailure, check_dependencies, photo, reel
from .model import ROOT, TABS, History, parse_link


def brief(exc):
    if type(exc) in (ValueError, TemporaryFailure):
        reason = str(exc)
        if reason.startswith(
            (
                "Reel ",
                "yt-dlp ",
                "No matching ",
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


async def download(context, history, jobs):
    pending = deque(enumerate(jobs))
    retries = []
    loop = asyncio.get_running_loop()
    halted = asyncio.Event()
    if not jobs:
        return 0
    is_video = jobs[0][0].kind == "reel"
    cookies = (
        await context.cookies([ROOT, "https://m.facebook.com"]) if is_video else []
    )
    stop = threading.Event()
    errors = []
    completed = 0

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
                print(f"Start {item.kind} {item.id}", flush=True)
                if is_video:
                    path = await asyncio.to_thread(
                        reel, item, name, history.output, cookies, stop
                    )
                else:
                    path = await photo(context, item, name, history.output)
                history.finish(item, path)
                completed += 1
                print(
                    f"OK {item.id} ({path.suffix[1:]}, {path.stat().st_size:,} bytes)",
                    flush=True,
                )
            except StopRun as exc:
                if not stop.is_set():
                    errors.append(exc)
                stop.set()
                halted.set()
            except Exception as exc:  # noqa: BLE001 - isolate item failures, never log signed URLs.
                if stop.is_set():
                    return
                if isinstance(exc, BrowserError) and (
                    context.browser is None or not context.browser.is_connected()
                ):
                    errors.append(StopRun("Browser disconnected."))
                    stop.set()
                    halted.set()
                elif path is None and retryable(exc) and attempt < len(RETRY_DELAYS):
                    delay = RETRY_DELAYS[attempt]
                    heapq.heappush(
                        retries, (loop.time() + delay, index, attempt + 1, item, name)
                    )
                    print(
                        f"Retry {item.id} {attempt + 1}/{len(RETRY_DELAYS)} in {delay}s: {brief(exc)}",
                        flush=True,
                    )
                else:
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


async def run(args, targets, history):
    failed = 0
    scanned = skipped = saved = 0
    if not args.scan_only and any(TABS.get(t.kind, t.kind) == "reel" for t in targets):
        check_dependencies()
    async with session() as context:
        await login(context)
        for source in targets:
            try:
                if args.resume:
                    records = [
                        (item, args.name or name)
                        for item, name in history.items(source)
                        if not history.done(item)
                    ]
                    if args.limit:
                        records = records[: args.limit]
                    if not records and not history.items(source):
                        raise StopRun(
                            "No saved scan for this source. Run without --resume first."
                        )
                    reason = "resume"
                else:
                    records, reason = await collect(
                        context, source, history, args.limit, args.name
                    )
            except (ValueError, BrowserError) as exc:
                failed += 1
                print(f"Scan failed ({source.kind}): {brief(exc)}")
                continue
            scanned += len(records)
            print(f"{source.kind}: {len(records)} items ({reason})")
            if reason in ("idle", "stalled"):
                print("No more new links observed. Full coverage cannot be verified.")
                if reason == "stalled":
                    failed += 1
            if args.scan_only:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                filename = f"{source.kind}-{source.id}-{stamp}.txt"
                with (history.output / filename).open("x", encoding="utf-8") as dest:
                    dest.writelines(item.url + "\n" for item, _ in records)
                print(f"Local URL list: {filename}")
                continue
            pending = [(item, name) for item, name in records if not history.done(item)]
            skipped += len(records) - len(pending)
            failures = await download(context, history, pending)
            failed += failures
            saved += len(pending) - failures
    print(f"Selected={scanned} Saved={saved} Skipped={skipped} Errors={failed}")
    return 1 if failed else 0


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Download authorized Facebook Reels and Photos using a dedicated local Chromium profile."
    )
    p.add_argument(
        "urls", nargs="*", help="Quoted profile.php tab or single reel/photo links"
    )
    p.add_argument("--limit", type=int, help="Select at most N unique items per source")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--scan-only", action="store_true", help="Collect IDs only, without downloading"
    )
    modes.add_argument(
        "--resume",
        action="store_true",
        help="Only retry pending or missing files from saved scans",
    )
    p.add_argument("--name", help="Override profile name in filenames")
    p.add_argument("--output", type=Path, default=Path("downloads"))
    args = p.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        p.error("--limit must be positive")
    if not args.urls:
        p.error("Supply at least one Facebook URL. See README.md.")
    targets = list(dict.fromkeys(parse_link(url) for url in args.urls))
    if None in targets:
        p.error(
            "Unsupported URL. Use HTTPS profile.php?id=...&sk=reels_tab or photos, /reel/ID or /photo.php?fbid=ID."
        )
    try:
        history = History(args.output.resolve())
        try:
            return asyncio.run(run(args, targets, history))
        finally:
            history.close()
    except (KeyboardInterrupt, EOFError):
        print("Stopped. Saved progress retained.")
        return 130
    except StopRun as exc:
        print(f"Stopped: {exc}")
        return 2
    except BrowserError as exc:
        print(
            f"Browser {type(exc).__name__}. Check Chromium installation and browser window."
        )
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(
            f"Local {type(exc).__name__}. Check output directory, free space and permissions."
        )
        return 2
