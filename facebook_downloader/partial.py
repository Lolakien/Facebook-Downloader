"""Verified HTTP prefixes for Reel transfers belonging to a saved GUI task."""

import hashlib
import json
import os
import re
import stat
from contextlib import ExitStack, suppress
from contextvars import ContextVar
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.networking import Request, Response
from yt_dlp.networking.exceptions import HTTPError, TransportError

from .events import report

# A GUI ticket owns its directory and lock. asyncio.to_thread inherits this value.
active_cache = ContextVar("active_cache", default=None)
INTERVAL = 1024 * 1024


def regular(path):
    """Only modify ordinary files with a single link."""
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def safe_folder(folder):
    info = folder.lstat()
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def clear_cache(folder, item=None):
    """Only forget our own cache files. Never descend into the download tree."""
    if item and item.kind != "reel":
        return
    with suppress(OSError):
        if not safe_folder(folder):
            return
        for path in folder.iterdir():
            match = re.fullmatch(
                r"([0-9]{1,30})-[a-f0-9]{32}\.(part|json|tmp)", path.name
            )
            if match and (item is None or match[1] == item.id) and regular(path):
                path.unlink()
        folder.rmdir()


def fingerprint(response):
    # Never persist the signed URL, raw ETag, request headers or cookies.
    tag = response.get_header("ETag", "")
    if not re.fullmatch(r'"[!#-~]+"', tag):
        return None
    url = urlsplit(response.url)
    identity = [url.scheme, url.netloc, url.path, tag]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


class Prefix:
    def __init__(self, folder, info):
        fields = ["id", "format_id", "ext", "vcodec", "acodec", "width", "height"]
        key = json.dumps([info.get(field) for field in fields])
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        self.path = folder / f"{info['id']}-{digest}.part"
        self.meta = self.path.with_suffix(".json")
        self.digest = hashlib.sha256()
        self.count = self.saved = 0
        self.stream = None

    def load(self, stack):
        if (
            not safe_folder(self.path.parent)
            or not regular(self.meta)
            or not regular(self.path)
        ):
            return False
        if self.meta.stat().st_size > 1024:
            return False
        data = json.loads(self.meta.read_bytes())
        size, total = data["count"], data["total"]
        if not (type(size) is type(total) is int and 0 < size <= total):
            return False
        stream = stack.enter_context(self.path.open("r+b", buffering=0))
        remaining = size
        while remaining:
            block = stream.read(min(remaining, INTERVAL))
            if not block:
                return False
            self.digest.update(block)
            remaining -= len(block)
        if self.digest.hexdigest() != data["sha256"]:
            return False
        self.tag = data["tag"]
        if not isinstance(self.tag, str) or not re.fullmatch(r"[0-9a-f]{64}", self.tag):
            return False
        self.total = total
        self.count = self.saved = size
        self.stream = stream
        # Bytes beyond the last committed checkpoint may have torn during a crash.
        stream.truncate(size)
        stream.seek(0)
        return True

    def start(self, stack, tag, total):
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        if not safe_folder(self.path.parent):
            return False
        for file in (self.meta, self.path):
            if file.exists():
                if not regular(file):
                    return False
                file.unlink()
        self.stream = stack.enter_context(self.path.open("xb", buffering=0))
        self.tag, self.total = tag, total
        return True

    def append(self, block):
        if not block or self.stream is None:
            return
        try:
            if self.stream.write(block) != len(block):
                raise OSError("Incomplete cache write")
            self.digest.update(block)
            self.count += len(block)
            if not self.saved or self.count - self.saved >= INTERVAL:
                self.commit()
        except OSError:
            # An optional cache failure must not break an otherwise valid download.
            self.stream = None

    def commit(self):
        if self.stream is None or self.saved == self.count:
            return
        try:
            self._save()
        except OSError:
            self.stream = None

    def _save(self):
        os.fsync(self.stream.fileno())
        record = {
            "count": self.count,
            "total": self.total,
            "tag": self.tag,
            "sha256": self.digest.hexdigest(),
        }
        tmp = self.meta.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with tmp.open("x", encoding="ascii") as out:
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, self.meta)
        self.saved = self.count


class CachedResponse(Response):
    """Expose one full response to yt-dlp. Only the tail comes over the network."""

    def __init__(self, response, prefix):
        headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-range", "content-length")
        }
        headers["Content-Length"] = str(prefix.total)
        super().__init__(response, response.url, headers)
        self.prefix = prefix
        self.remaining = prefix.count

    def read(self, amt=None):
        if self.remaining:
            size = self.remaining if amt is None else min(amt, self.remaining)
            block = self.prefix.stream.read(size)
            if len(block) != size:
                raise TransportError("Incomplete read from Reel cache")
            self.remaining -= size
            return block
        block = self.fp.read(amt)
        self.prefix.append(block)
        return block


def resume_response(open_url, request, prefix):
    offset = min(prefix.count, prefix.total - 1)
    ranged = request.copy()
    ranged.headers["Range"] = f"bytes={offset}-"
    try:
        response = open_url(ranged)
    except HTTPError as exc:
        if exc.status != 416:
            raise
        exc.close()
        return None
    if response.status == 200 and not response.get_header("Content-Range"):
        return response  # Server ignored Range. Consume this full body exactly once.
    if (
        response.status == 206
        and not response.get_header("Content-Encoding")
        and response.get_header("Content-Range")
        == f"bytes {offset}-{prefix.total - 1}/{prefix.total}"
        and response.get_header("Content-Length") == str(prefix.total - offset)
        and fingerprint(response) == prefix.tag
    ):
        if offset == prefix.count:
            return response
        # The other track may have been interrupted after this one finished.
        prefix.stream.seek(offset)
        same = response.read(1) == prefix.stream.read(1)
        prefix.stream.seek(0)
        if same:
            return response
    response.close()
    return None


def cached_request(open_url, request, folder, info, stack):
    prefix = Prefix(folder, info)
    response = None
    with ExitStack() as files:
        try:
            ready = prefix.load(files)
        except (OSError, ValueError, KeyError, TypeError):
            ready = False
        if ready:
            response = resume_response(open_url, request, prefix)
            if response is not None and response.status == 206:
                stack.enter_context(files.pop_all())
                report("resumed", info["id"], prefix.count, prefix.total)
                stack.callback(response.close)
                stack.callback(prefix.commit)
                return CachedResponse(response, prefix)
    if ready:
        report("restarted", info["id"])
    if response is None:
        response = open_url(request)
    if response.status != 200 or response.get_header("Content-Range"):
        response.close()
        raise TransportError("Unexpected partial Reel response")
    tag = fingerprint(response)
    length = response.get_header("Content-Length", "")
    if (
        tag
        and re.fullmatch(r"[1-9][0-9]{0,18}", length)
        and not response.get_header("Content-Encoding")
    ):
        prefix = Prefix(folder, info)
        with suppress(OSError):
            if prefix.start(stack, tag, int(length)):
                stack.callback(response.close)
                stack.callback(prefix.commit)
                return CachedResponse(response, prefix)
    return response


class ReelYoutubeDL(YoutubeDL):
    """Limit caching to plain HTTP media. Leave extraction, merging and progress to yt-dlp."""

    _transfer = None
    expected_id = None

    def dl(self, name, info, subtitle=False, test=False):
        folder = active_cache.get()
        if (
            folder is None
            or subtitle
            or test
            or info.get("protocol") not in ("http", "https")
            or info.get("id") != self.expected_id
            or info.get("fragments")
            or info.get("downloader_options")
            or not re.fullmatch(r"[0-9]{1,30}", str(info.get("id", "")))
        ):
            return super().dl(name, info, subtitle, test)
        with ExitStack() as stack:
            self._transfer = folder, info, stack
            try:
                return super().dl(name, info, subtitle, test)
            finally:
                self._transfer = None

    def urlopen(self, req):
        if self._transfer and isinstance(req, Request):
            folder, info, stack = self._transfer
            if (
                req.url == info["url"]
                and req.method == "GET"
                and "Range" not in req.headers
            ):
                return cached_request(super().urlopen, req, folder, info, stack)
        return super().urlopen(req)
