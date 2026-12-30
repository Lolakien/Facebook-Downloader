"""The worker owns Chromium, the asyncio loop and all SQLite connections."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from queue import SimpleQueue
from threading import Thread

from playwright.async_api import Error as BrowserError

from .browser import StopRun, login, session
from .cli import export_scan
from .events import observer, report
from .history import FOLDERS, History
from .inputs import load_targets
from .media import check_dependencies
from .model import TABS, Media
from .queue import brief, download
from .scanner import collect

SCAN, BOTH, RESUME = "Scan Only", "Scan & Download", "Resume"


def parse(text):
    if len(text.split()) != 1 or text.lower().count("https://") != 1:
        raise ValueError("Enter one tab URL")
    return load_targets([text.strip()])[0]


@dataclass(frozen=True)
class Job:
    source: Media
    root: Path
    mode: str
    limit: int | None

    @property
    def folder(self):
        return Path(f"Profile_{self.source.id}") / FOLDERS[TABS[self.source.kind]]


async def execute(context, job):
    source = job.source
    if job.mode != SCAN and TABS[source.kind] == "reel":
        check_dependencies()
    history = History(job.root)
    try:
        history.destination(source)
        if job.mode == RESUME:
            records = history.pending(source, job.limit)
            report("found", [m for m, _ in records])
            reason = "resume"
        else:
            records, reason = await collect(context, source, history, job.limit, None)
        note = {
            "idle": " · No new links, coverage uncertain",
            "stalled": " · Scan stalled, partial results",
            "limit": " · Limit reached",
            "grid-end": " · Grid end observed",
        }.get(reason, "")
        if job.mode == SCAN:
            export_scan(history, source, records)
            report("phase", "Scanned")
            return "URL list saved in Save Location" + note
        report("phase", "Downloading")
        pending = []
        for i, (item, name) in enumerate(records):
            if i % 100 == 0:
                await asyncio.sleep(0)
            if job.mode != RESUME and history.done(source, item):
                row = history.db.execute(
                    "SELECT filename FROM media WHERE kind=? AND id=?",
                    (item.kind, item.id),
                ).fetchone()
                report("item", item, "Skipped", history.output / row[0])
            else:
                pending.append((item, name))
        errors = await download(context, history, pending, source=source)
        return (
            "Finished with errors"
            if errors
            else "Nothing pending"
            if not pending
            else "Finished"
        ) + note
    finally:
        history.close()


class Worker(Thread):
    def __init__(self, job=None):
        super().__init__(name="facebook-engine")
        self.events = SimpleQueue()
        self.first = job
        self.loop = self.task = self.commands = None
        self.ending = False
        self.message = "Signed out"

    def send(self, key, *values):
        self.events.put((key, values))

    def submit(self, job):
        try:
            self.loop.call_soon_threadsafe(self.commands.put_nowait, job)
        except RuntimeError:
            return  # Browser already closed, the event pump will reset the UI.

    def stop(self):
        if self.ending:
            return
        self.ending = True
        if self.loop and self.task:
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass

    async def serve(self):
        self.commands = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        if self.ending:
            return
        observer.set(self.send)
        async with session() as context:
            await login(context)
            context.browser.on(
                "disconnected", lambda *_: self.commands.put_nowait(None)
            )
            job = self.first
            self.send("online")
            while True:
                if job is None:
                    job = await self.commands.get()
                    if job is None:
                        raise StopRun("Browser disconnected.")
                self.send(
                    "phase", "Loading history" if job.mode == RESUME else "Scanning"
                )
                try:
                    result = await execute(context, job)
                except ValueError as exc:
                    result = brief(exc)
                self.send("done", result)
                job = None

    def run(self):
        try:
            asyncio.run(self.serve())
        except asyncio.CancelledError:
            self.message = "Stopped · Session closed"
        except StopRun as exc:
            self.message = str(exc)
        except BrowserError:
            self.message = (
                "Chromium unavailable or disconnected. Check login and installation."
            )
        except Exception as exc:  # noqa: BLE001 - keep credentials and temporary URLs out of UI
            self.message = (
                f"{type(exc).__name__} · Check output folder and application setup"
            )
