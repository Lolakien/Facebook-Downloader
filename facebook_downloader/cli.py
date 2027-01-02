"""Command line entry point for ordered, single-session batches."""

import argparse
import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Error as BrowserError

from .browser import MissingDependency, StopRun, login, session
from .history import History
from .inputs import load_targets
from .media import check_dependencies
from .model import TABS
from .queue import brief, download
from .scan_report import COVERAGE_WARNINGS, export_scan
from .scanner import collect


@dataclass
class BatchTotals:
    """Keep source discovery errors separate from individual item failures."""

    scanned: int = 0
    skipped: int = 0
    saved: int = 0
    failed: int = 0
    scan_errors: int = 0

    def summary(self, scan_only):
        if scan_only:
            return f"Discovered={self.scanned} ScanErrors={self.scan_errors}"
        return (
            f"Selected={self.scanned} Saved={self.saved} Skipped={self.skipped} "
            f"Errors={self.failed} Files={self.saved} Deferred=0 Unprocessed=0 "
            f"ScanErrors={self.scan_errors}"
        )


async def run(args, targets, history):
    totals = BatchTotals()
    if not args.scan_only and any(TABS[t.kind] == "reel" for t in targets):
        check_dependencies()
    async with session() as context:
        await login(context)
        for index, source in enumerate(targets, 1):
            print(f"[{index}/{len(targets)}] {source.kind} {source.id}", flush=True)
            try:
                if args.resume:
                    reason = "resume"
                    records = [
                        (item, args.name or name)
                        for item, name in history.pending(source, args.limit)
                    ]
                else:
                    records, reason = await collect(
                        context, source, history, args.limit, args.name
                    )
            except (ValueError, BrowserError) as exc:
                if isinstance(exc, BrowserError) and (
                    context.browser is None or not context.browser.is_connected()
                ):
                    raise StopRun("Browser disconnected.") from exc
                totals.scan_errors += 1
                print(f"Scan failed ({source.kind}): {brief(exc)}")
                continue
            totals.scanned += len(records)
            print(f"{source.kind}: {len(records)} items ({reason})")
            if reason in COVERAGE_WARNINGS:
                print("No more new links observed. Full coverage cannot be verified.")
                if reason == "stalled":
                    totals.scan_errors += 1
            if args.scan_only:
                export_scan(history, source, records)
                continue
            pending = []
            skipped_items = []
            for item, name in records:
                if args.resume or not history.done(source, item):
                    pending.append((item, name))
                else:
                    skipped_items.append(item)
            already_saved = len(records) - len(pending)
            totals.skipped += already_saved
            download_errors = await download(
                context,
                history,
                pending,
                source=source,
                skipped=skipped_items,
                scan_status=reason,
            )
            totals.failed += download_errors
            totals.saved += len(pending) - download_errors
            print(
                f"{source.kind} {source.id}: Saved={len(pending) - download_errors} "
                f"Skipped={already_saved} DownloadErrors={download_errors}",
                flush=True,
            )
    print(totals.summary(args.scan_only))
    return int(bool(totals.failed or totals.scan_errors))


def argument_parser():
    p = argparse.ArgumentParser(
        description="Download authorized Facebook Reels and Photos with manual sign-in in a temporary Chromium session."
    )
    p.add_argument(
        "urls", nargs="*", help="Quoted Facebook profile Reels or Photos tab URLs"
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
    return p


def main(argv=None):
    p = argument_parser()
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
        with closing(History(args.output.resolve())) as history:
            return asyncio.run(run(args, targets, history))
    except (KeyboardInterrupt, EOFError):
        print("Stopped. Saved progress retained.")
        return 130
    except (StopRun, MissingDependency) as exc:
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
