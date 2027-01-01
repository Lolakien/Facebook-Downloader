"""Per-tab results. Never serialize session data, paths, or temporary URLs."""

import asyncio
import json
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from .browser import StopRun

RUNS = Path("local/runs")


class RunLog:
    def __init__(self, source, jobs, skipped, status):
        self.source = source
        self.status = status
        self.results = {item.id: {"id": item.id, "result": "SKIPPED"} for item in skipped}
        for item, _ in jobs:
            self.record(item, "UNPROCESSED")

    def record(self, item, result, reason=None):
        row = {"id": item.id, "result": result}
        if reason:
            row["reason"] = reason
        self.results[item.id] = row

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        counts = Counter(row["result"] for row in self.results.values())
        stopped = None
        if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError)):
            stopped = "CANCELLED"
        elif isinstance(error, StopRun):
            stopped = "CHECK_ACCESS"
        elif kind:
            stopped = kind.__name__
        report = dict(
            profile=self.source.id,
            tab=self.source.kind,
            scan_status=self.status,
            selected=len(self.results),
            skipped=counts["SKIPPED"],
            saved=counts["SAVED"],
            errors=counts["FAILED"],
            deferred=0,
            unprocessed=counts["UNPROCESSED"],
            stopped=stopped,
            files=counts["SAVED"],
            results=list(self.results.values()),
        )
        try:
            RUNS.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                "w", dir=RUNS, prefix="fb_", suffix=".json", encoding="utf-8", delete=False
            ) as file:
                json.dump(report, file, indent=2)
            print(f"DownloadReport={RUNS / Path(file.name).name}")
        except OSError:
            print("Cannot write local download log.")
