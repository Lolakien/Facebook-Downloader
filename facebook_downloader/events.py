"""Optional per-task observer, also inherited by asyncio.to_thread."""

from contextvars import ContextVar

observer = ContextVar("observer", default=None)


def report(event, *values):
    callback = observer.get()
    if callback is not None:
        callback(event, *values)
