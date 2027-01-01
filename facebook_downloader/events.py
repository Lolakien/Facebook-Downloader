"""Optional per-task observer, also inherited by asyncio.to_thread."""

import asyncio
from contextvars import ContextVar

observer = ContextVar("observer", default=None)


def report(event, *values):
    callback = observer.get()
    if callback is not None:
        callback(event, *values)


pause_request = ContextVar("pause_request", default=None)


async def checkpoint():
    """Pause at a scan or transfer boundary, keeping Playwright responsive."""
    event = pause_request.get()
    if event and event.is_set():
        report("paused", True)
        while event.is_set():
            await asyncio.sleep(0.1)
        report("paused", False)
