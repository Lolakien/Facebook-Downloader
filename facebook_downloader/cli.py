"""Command line entry point for ordered, single-session batches."""

import argparse
import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from playwright.async_api import Error as BrowserError

from .browser import StopRun, login, session
from .history import History
from .inputs import load_targets
from .media import check_dependencies
from .model import TABS
from .queue import brief, download
from .scanner import collect


def resume_records(history, source, args):
    known = history.items(source)
    if not known:
        raise ValueError("No saved scan for this source. Run without --resume first.")
    pending = [
        (item, args.name or name)
        for item, name in known
        if not history.done(source, item)
    ]
    return pending[: args.limit], "resume"


def export_scan(history, source, records):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    filename = f"{source.kind}-{source.id}-{stamp}.txt"
    with (history.output / filename).open("x", encoding="utf-8") as dest:
        dest.writelines(item.url + "\n" for item, _ in records)
    print(f"Local URL list: {filename}")


async def run(args, targets, history):
    failed = 0
    scanned = skipped = saved = moved = 0
    if not args.scan_only and any(TABS.get(t.kind, t.kind) == "reel" for t in targets):
        check_dependencies()
    async with session() as context:
        await login(context)
        for index, source in enumerate(targets, 1):
            print(f"[{index}/{len(targets)}] {source.kind} {source.id}", flush=True)
            try:
                if args.resume:
                    records, reason = resume_records(history, source, args)
                else:
                    records, reason = await collect(
                        context, source, history, args.limit, args.name
                    )
            except (ValueError, BrowserError) as exc:
                if isinstance(exc, BrowserError) and (
                    context.browser is None or not context.browser.is_connected()
                ):
                    raise StopRun("Browser disconnected.") from exc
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
                export_scan(history, source, records)
                continue
            pending = []
            counts = {"moved": 0, "skipped": 0}
            failures = 0
            for item, name in records:
                try:
                    action = history.prepare(source, item, name)
                except (FileExistsError, ValueError) as exc:
                    history.failed(source, item)
                    print(f"Failed {item.id}: {brief(exc)}")
                    failures += 1
                    continue
                if action == "download":
                    pending.append((item, name))
                else:
                    counts[action] += 1
                    if action == "moved":
                        print(f"Moved {item.kind} {item.id}", flush=True)
            moved += counts["moved"]
            skipped += counts["skipped"]
            download_errors = await download(context, history, pending, source=source)
            failures += download_errors
            failed += failures
            saved += len(pending) - download_errors
            print(
                f"{source.kind} {source.id}: Saved={len(pending) - download_errors} "
                f"Moved={counts['moved']} Skipped={counts['skipped']} DownloadErrors={failures}",
                flush=True,
            )
    print(
        f"Selected={scanned} Saved={saved} Moved={moved} Skipped={skipped} Errors={failed}"
    )
    return 1 if failed else 0


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Download authorized Facebook Reels and Photos with manual sign-in in a temporary Chromium session."
    )
    p.add_argument(
        "urls", nargs="*", help="Quoted profile.php tab or single reel/photo links"
    )
    p.add_argument(
        "--input", type=Path, help="UTF-8 text file, one Facebook URL per line"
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
    try:
        targets = load_targets(args.urls, args.input)
    except ValueError as exc:
        p.error(str(exc))
    except OSError as exc:
        p.error(f"Cannot read --input ({type(exc).__name__})")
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
    except ValueError as exc:
        print(f"Storage error: {brief(exc)}")
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(
            f"Local {type(exc).__name__}. Check output directory, free space and permissions."
        )
        return 2
