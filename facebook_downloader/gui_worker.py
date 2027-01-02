"""The worker owns Chromium, the asyncio loop and all SQLite connections."""

import asyncio
import sqlite3
from contextlib import closing, nullcontext
from queue import SimpleQueue
from threading import Event, Thread

from playwright.async_api import Error as BrowserError

from .browser import MissingDependency, StopRun, guard, login, session
from .events import checkpoint, observer, pause_request, report
from .history import History
from .media import check_dependencies
from .model import TABS
from .queue import brief, download
from .recovery import BOTH, RESUME, SCAN, Job, RecoveryError
from .scan_report import export_scan, scan_note
from .scanner import collect


async def execute(context, job: Job):
    guard(context)
    if job.mode not in (SCAN, BOTH, RESUME):
        raise RecoveryError("Unknown job mode.")
    source = job.source
    if job.mode != SCAN and TABS[source.kind] == "reel":
        check_dependencies()
    ticket = job.ticket
    selected = ticket.selection(job) if ticket else None
    with closing(History(job.root)) as history:
        if selected is not None:
            # A restored limit refers to the original batch, not the next N pending IDs.
            if not (job.root / job.folder / "history.sqlite3").is_file():
                raise RecoveryError(
                    "History unavailable. Reconnect the original drive and retry."
                )
            report("phase", "Loading history")
            names = dict(history.items(source))
            if any(item not in names for item in selected):
                raise RecoveryError(
                    "Saved IDs are missing from this tab's history. Check Save Location."
                )
            records = [(item, names[item]) for item in selected]
            report("found", selected)
            reason = "resume"
        elif job.mode == RESUME:
            records = []
            for record in history.check_history(source, job.limit):
                await asyncio.sleep(0)
                await checkpoint()
                if record is not None:
                    records.append(record)
            report("found", [m for m, _ in records])
            reason = "resume"
        else:
            history.destination(source)
            records, reason = await collect(context, source, history, job.limit, None)
        note = scan_note(reason)
        if job.mode == SCAN:
            export_scan(history, source, records)
            report("phase", "Scanned")
            return "URL list saved in Save Location" + note
        if ticket and selected is None:
            if not records:
                ticket.discard()
                return "Nothing pending" + note
            ticket.pin(records)
        report("phase", "Downloading")
        pending = []
        skipped = []
        already_checked = job.mode == RESUME and selected is None
        for item, name in records:
            await checkpoint()
            await asyncio.sleep(0)
            path = None if already_checked else history.completed_path(source, item)
            if path is None:
                pending.append((item, name))
            else:
                skipped.append(item)
                report("item", item, "Skipped", path)
        with ticket.track(skipped) if ticket else nullcontext():
            errors = await download(
                context,
                history,
                pending,
                source=source,
                skipped=skipped,
                scan_status=reason,
            )
        if errors:
            return "Finished with errors" + note
        if ticket:
            ticket.discard()
        if not pending:
            return "Nothing pending" + note
        return "Finished" + note


class Worker(Thread):
    def __init__(self, job=None):
        super().__init__(name="facebook-engine")
        self.events = SimpleQueue()
        self.first = job
        self.loop = self.task = self.commands = None
        self.ending = False
        self.cancelled = Event()
        self.paused = Event()
        self.blocked = False
        self.active = None
        self.message = "Signed out"

    def send(self, key, *values):
        self.events.put((key, values))

    def _schedule(self, callback, *args):
        if self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                pass  # Loop already closed.

    def submit(self, job):
        if self.ending or self.blocked or self.commands is None:
            return
        self.paused.clear()
        self.cancelled.clear()
        self._schedule(self.commands.put_nowait, job)

    def stop(self):
        """Cancel one task. The session and login live in the parent coroutine."""
        if not self.ending and not self.cancelled.is_set():
            self.cancelled.set()
            self._schedule(self._cancel_job)

    def _cancel_job(self):
        if not self.cancelled.is_set():
            return
        if self.active is not None:
            if not self.active.cancelling():
                self.active.cancel()
        elif self.first is not None:
            self.first = None
            self.paused.clear()
            self.cancelled.clear()
            self.send("done", "Stopped")

    def shutdown(self):
        if self.ending:
            return
        self.ending = True
        self._schedule(self._close)

    def _close(self):
        if self.active is not None:
            # Let the job finish cleanup before exiting the browser context.
            if not self.active.cancelling():
                self.active.cancel()
        elif self.task is not None:
            self.task.cancel()

    def _disconnected(self, *_):
        if not self.ending:
            self.message = "Browser disconnected."
            self.shutdown()

    async def _jobs(self, context):
        await login(context)
        self.send("online")
        while not self.ending:
            if self.first is not None:
                job, self.first = self.first, None
            else:
                job = await self.commands.get()
            if self.ending:
                break
            if self.cancelled.is_set():
                self.paused.clear()
                self.cancelled.clear()
                self.send("done", "Stopped")
                continue
            self.send("phase", "Loading history" if job.mode == RESUME else "Scanning")
            self.active = asyncio.create_task(execute(context, job))
            try:
                result = await self.active
            except asyncio.CancelledError:
                result = "Stopped"
            except (MissingDependency, RecoveryError) as exc:
                result = str(exc)
            except ValueError as exc:
                result = brief(exc)
            except (OSError, sqlite3.Error, BrowserError) as exc:
                result = type(exc).__name__ + " · Check browser or save location"
            finally:
                self.active = None
                self.paused.clear()
                self.cancelled.clear()
            if not self.ending:
                self.send("done", result)

    async def serve(self):
        self.commands = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        if self.ending:
            return
        observer.set(self.send)
        pause_request.set(self.paused)
        async with session() as context:
            context.browser.on("disconnected", self._disconnected)
            try:
                if self.cancelled.is_set():
                    self._cancel_job()
                await self._jobs(context)
            except Exception as exc:  # noqa: BLE001 - hold the session for inspection
                # Stop automation on access or session errors. Only explicit logout
                # or exit disposes the browser, so the user can inspect it.
                if not self.ending:
                    self.blocked = True
                    reason = (
                        str(exc) if isinstance(exc, StopRun) else type(exc).__name__
                    )
                    self.send("blocked", reason)
                    await asyncio.Event().wait()

    def run(self):
        try:
            asyncio.run(self.serve())
        except asyncio.CancelledError:
            if self.message == "Signed out":
                self.message = "Session closed"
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
