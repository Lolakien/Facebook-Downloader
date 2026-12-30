"""Local stall diagnostics, no frame locals, URLs, account IDs or source lines."""

import sys
import threading
import time
from pathlib import Path
from traceback import walk_stack


def snapshot(reason, phase, completed):
    lines = [f"{reason} | {phase} | saved={completed}"]
    for n, frame in enumerate(sys._current_frames().values()):
        lines.append(f"Thread {n}")
        for f, line in walk_stack(frame):
            lines.append(
                f"  {Path(f.f_code.co_filename).name}:{line} {f.f_code.co_name}"
            )
    return "\n".join(lines) + "\n"


class Watchdog:
    def __init__(self):
        self.cancel = threading.Event()

    def start(self):
        self.cancel = threading.Event()
        self.beat("Login", 0)
        threading.Thread(
            target=self.watch, args=(self.cancel,), daemon=True, name="gui-monitor"
        ).start()

    def beat(self, phase, count):
        self.last = time.monotonic(), phase, count

    def stop(self):
        self.cancel.set()

    def watch(self, cancel):
        previous = None
        since = time.monotonic()
        while not cancel.wait(2):
            heartbeat, phase, count = self.last
            now = time.monotonic()
            if (phase, count) != previous:
                previous = (phase, count)
                since = now
            if now - heartbeat >= 15:
                reason = "UI unresponsive"
            elif phase == "Downloading" and now - since >= 90:
                reason = "No new completed file for 90 seconds"
            else:
                continue
            try:
                log = Path("local/gui-stall.log")
                log.parent.mkdir(exist_ok=True)
                log.write_text(snapshot(reason, phase, count), encoding="utf-8")
            except OSError:
                pass
            if cancel.wait(30):
                return
