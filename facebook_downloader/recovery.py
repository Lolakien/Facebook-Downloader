"""Local GUI tasks. Per-tab history is still authoritative for file validation."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from .events import observer
from .history import profile_folder
from .inputs import parse_target
from .model import TABS, Media, target_url
from .partial import active_cache, clear_cache

SCAN, BOTH, RESUME = "Scan Only", "Scan & Download", "Resume"


class RecoveryError(Exception):
    """Only fixed, user-facing text. Do not expose raw paths or URLs in errors."""


@dataclass(frozen=True)
class Job:
    source: Media
    root: Path
    mode: str
    limit: int | None
    ticket: "Ticket | None" = None

    @property
    def folder(self):
        return profile_folder(self.source)


@dataclass(frozen=True)
class SavedTask:
    job: Job
    total: int | None
    completed: int
    started: str


@contextmanager
def database(path):
    # GUI and worker never share connections. Each checkpoint commits independently.
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        yield db


class RecoveryStore:
    def __init__(self, path: Path):
        self.path = path

    def register(self, job: Job) -> Job:
        if job.mode == SCAN or job.ticket:
            return job
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with database(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL, root TEXT NOT NULL, mode TEXT NOT NULL, max_items INTEGER,
                started TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                selection TEXT, total INTEGER, completed INTEGER NOT NULL DEFAULT 0
            )""")
            # Rebuild the tab URL so pasted tracking parameters never reach disk.
            result = db.execute(
                "INSERT INTO tasks(url,root,mode,max_items) VALUES (?,?,?,?)",
                (target_url(job.source), str(job.root), job.mode, job.limit),
            )
            return replace(job, ticket=Ticket(self.path, result.lastrowid))

    def list_tasks(self) -> list[SavedTask]:
        if not self.path.exists():
            return []
        with database(self.path) as db:
            rows = db.execute(
                "SELECT id,url,root,mode,max_items,total,completed,started FROM tasks ORDER BY id DESC"
            )
            tasks = []
            for key, url, root, mode, limit, total, done, started in rows:
                source = parse_target(url)
                if (
                    not Path(root).is_absolute()
                    or mode not in (BOTH, RESUME)
                    or (limit is not None and not 1 <= limit <= 2147483647)
                    or (total is not None and not 0 <= done <= total)
                ):
                    raise RecoveryError("Invalid recovery data.")
                job = Job(source, Path(root), mode, limit, Ticket(self.path, key))
                tasks.append(SavedTask(job, total, done, started))
            return tasks


@dataclass(frozen=True)
class Ticket:
    path: Path
    key: int

    @property
    def cache(self):
        return self.path.parent / f"reel-parts-{self.key}"

    def discard(self):
        # Only remove this ticket's private cache after committing the deletion.
        with database(self.path) as db:
            db.execute("DELETE FROM tasks WHERE id=?", (self.key,))
        clear_cache(self.cache)

    def pin(self, records):
        """Freeze membership and order before the first transfer, including Limit."""
        ids = [item.id for item, _ in records]
        with database(self.path) as db:
            changed = db.execute(
                "UPDATE tasks SET selection=?, total=? WHERE id=? AND selection IS NULL",
                (json.dumps(ids), len(ids), self.key),
            )
            if changed.rowcount != 1:
                raise RecoveryError("Task changed. Reopen Unfinished to refresh.")

    def selection(self, job):
        with database(self.path) as db:
            row = db.execute(
                "SELECT selection,total FROM tasks WHERE id=? AND url=? AND root=? AND mode=? AND max_items IS ?",
                (self.key, target_url(job.source), str(job.root), job.mode, job.limit),
            ).fetchone()
        if not row:
            raise RecoveryError("Task unavailable. Reopen Unfinished to refresh.")
        data, total = row
        if data is None and total is None:
            return None
        try:
            ids = json.loads(data)
            if (
                not isinstance(ids, list)
                or len(ids) != total
                or (job.limit is not None and len(ids) > job.limit)
                or any(
                    not isinstance(i, str) or not re.fullmatch(r"[0-9]{1,30}", i)
                    for i in ids
                )
                or len(set(ids)) != len(ids)
            ):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise RecoveryError(
                "Invalid saved selection. Check the original history."
            ) from exc
        return [Media(TABS[job.source.kind], i) for i in ids]

    @contextmanager
    def track(self, skipped):
        """The count is for display only. Never use it as a resume offset."""
        completed = len(skipped)
        forward = observer.get()

        def update():
            try:
                with database(self.path) as db:
                    db.execute(
                        "UPDATE tasks SET completed=? WHERE id=?", (completed, self.key)
                    )
            except sqlite3.Error:
                # A stale counter must not turn an already published file into a failure.
                pass

        def on_event(event, *args):
            nonlocal completed
            if event == "item" and args[1] == "Completed":
                clear_cache(self.cache, args[0])
                completed += 1
                update()
            if forward:
                forward(event, *args)

        update()
        cache_token = active_cache.set(self.cache)
        token = observer.set(on_event)
        try:
            yield
        finally:
            observer.reset(token)
            active_cache.reset(cache_token)
