"""Download into staging, validate the file, then publish it atomically."""

import asyncio
import json
import os
import re
import shutil
import subprocess
from http.cookiejar import Cookie
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from PIL import Image
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from .browser import MissingDependency, StopRun, check_access, guard, watch_access
from .events import report
from .model import ROOT, clean_name, parse_link
from .verify import verify_video


class ReelDenied(ValueError):
    """A 403 can be item-specific, but repeated denials must stop the job."""


class TemporaryFailure(ValueError):
    """A fresh attempt can recover without changing access permissions."""


class QuietLogger:
    # yt-dlp errors may contain signed links. Only report classified failures.
    def debug(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        pass


def scoped_session(ydl, cookies):
    for c in cookies:
        domain = c["domain"].lower()
        if domain.lstrip(".") not in {
            "facebook.com",
            "www.facebook.com",
            "m.facebook.com",
        }:
            continue
        expires = int(c["expires"]) if c["expires"] > 0 else None
        ydl.cookiejar.set_cookie(
            Cookie(
                version=0,
                name=c["name"],
                value=c["value"],
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=domain.startswith("."),
                domain_initial_dot=domain.startswith("."),
                path=c["path"],
                path_specified=True,
                secure=True,
                expires=expires,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
            )
        )


def video_quality(path):
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    info = json.loads(probe.stdout)
    stream = info["streams"][0]
    side = min(stream["width"], stream["height"])
    if side <= 0 or float(info["format"]["duration"]) <= 0:
        raise ValueError("Invalid video")
    verify_video(path)
    return f"{side}p"


def place(path, dest):
    """Exclusive creation even when another process wins the race."""
    try:
        os.link(path, dest)
    except FileExistsError:
        raise
    except OSError:
        out = dest.open("xb")
        identity = os.fstat(out.fileno())
        try:
            with out, path.open("rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
        except BaseException:
            if dest.exists() and os.path.samestat(identity, dest.lstat()):
                dest.unlink()
            raise


def publish(path, output, name, quality, item):
    dest = output / f"{clean_name(name)}-{quality}-{item.id}{path.suffix.lower()}"
    # Preserve user files, including files restored from a different history.
    if dest.exists() or dest.is_symlink():
        raise FileExistsError("Destination already exists")
    place(path, dest)
    return dest


async def finish_transfer(func, *args, stop=None):
    """Join a file worker on cancellation before reusing its folder/session."""
    task = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if stop is not None:
            stop.set()
        try:
            # If publication already won the race, the queue must record it.
            return await task
        except StopRun:
            raise
        except Exception:
            raise asyncio.CancelledError from None


def reel(item, name, output, cookies, stop):
    from time import monotonic

    last = 0.0

    def progress(info):
        nonlocal last
        now = monotonic()
        if now - last >= 0.25:
            last = now
            report(
                "transfer",
                item,
                info.get("downloaded_bytes") or 0,
                info.get("total_bytes") or info.get("total_bytes_estimate"),
                info.get("speed") or 0,
            )
        if stop.is_set():
            raise asyncio.CancelledError

    with TemporaryDirectory(dir=output) as temp:
        opts = {
            "outtmpl": str(Path(temp) / "media.%(ext)s"),
            "noplaylist": True,
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4/mkv",
            "quiet": True,
            "noprogress": True,
            "logger": QuietLogger(),
            "cachedir": False,
            "socket_timeout": 30,
            "retries": 0,
            "fragment_retries": 0,
            "extractor_retries": 0,
            "progress_hooks": [progress],
            "skip_unavailable_fragments": False,
        }
        try:
            with YoutubeDL(opts) as ydl:
                scoped_session(ydl, cookies)
                data = ydl.extract_info(item.url, download=True)
        except DownloadError as exc:
            msg = str(exc).lower()
            if re.search(r"\b429\b|checkpoint|rate limit|too many requests", msg):
                raise StopRun("Facebook limited access. Stop and retry later.") from None
            if "login" in msg or "log in" in msg or "sign in" in msg:
                raise StopRun("Reel requires login. Check access before resuming.") from None
            if re.search(r"\b401\b|verification required|confirm your identity", msg):
                raise StopRun("Facebook verification required.") from None
            if re.search(r"\b403\b", msg):
                raise ReelDenied("Reel HTTP 403") from None
            if re.search(r"\b404\b", msg):
                raise ValueError("Reel HTTP 404") from None
            if re.search(
                r"\b(408|500|502|503|504)\b|timed? ?out|connection reset|temporarily unavailable|incomplete read",
                msg,
            ):
                raise TemporaryFailure("yt-dlp temporary download failure") from None
            raise ValueError("yt-dlp extraction or download failed") from None
        if not data or str(data.get("id")) != item.id:
            raise ValueError("Unexpected video ID")
        files = [
            p
            for p in Path(temp).glob("media.*")
            if p.suffix in (".mp4", ".mkv", ".webm", ".mov")
        ]
        if len(files) != 1:
            raise ValueError("Missing or ambiguous video output")
        path = files[0]
        quality = video_quality(path)
        if stop.is_set():
            raise asyncio.CancelledError
        return publish(
            path,
            output,
            name or data.get("uploader") or "Facebook",
            quality,
            item,
        )


VIEWER = r"""expected => {
 const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(
    n => n.getClientRects().length && !n.closest('[hidden],[aria-hidden="true"]'));
 if (dialogs.length > 1) return null;
 const modal = dialogs[0];
 const root = modal || document.querySelector('[role="main"],main') || document.body;
 const candidates = Array.from(root.querySelectorAll('img')).filter(img => {
    const r=img.getBoundingClientRect();
    return !img.closest('[hidden],[aria-hidden="true"]') &&
        Math.max(r.width,r.height)>=180 && r.width>0 && r.height>0 &&
        r.right>0 && r.left<innerWidth && r.bottom>0 && r.top<innerHeight &&
        !img.closest('a[href], [role="navigation"], [role="complementary"]');
 });
 if (!candidates.length) return null;
 // A single image in main can be a placeholder or unrelated content.
 // Prefer an explicit ID. For a standalone viewer, require matching page
 // metadata as well as the image URL. Never resolve ambiguity by size.
 const tagged = i => i.closest('[data-fbid]')?.dataset.fbid;
 const linked = candidates.filter(i => tagged(i) === expected);
 let pool = linked;
 if (!linked.length) {
    if (candidates.some(i => tagged(i) !== undefined)) return [];
    if (modal) {
        pool = candidates;
    } else {
        const meta = key => document.querySelector('meta[property="og:'+key+'"]')?.content;
        const url = meta('url');
        const image = meta('image');
        if (!url || !image) return [];
        let canonical;
        try { canonical = new URL(url); } catch { return []; }
        if (canonical.origin !== location.origin ||
            !/^\/photo(?:\.php)?\/?$/.test(canonical.pathname) ||
            canonical.searchParams.getAll('fbid').join(',') !== expected) return [];
        pool = candidates.filter(i => (i.currentSrc || i.src) === image);
    }
 }
 if (pool.length !== 1) return [];
 const img = pool[0];
 if (img.closest('[aria-busy="true"]')) return null;
 if (!img.complete || !img.naturalWidth || !img.naturalHeight) return null;
 const choices=[{url:img.currentSrc||img.src,width:img.naturalWidth}];
 for (const part of img.srcset.split(',')) {
    const [url,w]=part.trim().split(/\s+/);
    if (/^\d+w$/.test(w)) choices.push({url,width:parseInt(w)});
 }
 return {explicit: !!linked.length, choices: choices.sort((a,b)=>b.width-a.width)};
}"""


def image_host(url):
    p = urlsplit(url)
    return (
        p.scheme == "https"
        and p.hostname
        and p.hostname.endswith((".fbcdn.net", ".fbsbx.com"))
        and not p.username
        and not p.password
        and p.port in (None, 443)
    )


def save_image(body, name, item, output):
    with TemporaryDirectory(dir=output) as temp:
        path = Path(temp) / "image"
        path.write_bytes(body)
        with Image.open(path) as im:
            ext = {
                "JPEG": "jpg",
                "PNG": "png",
                "WEBP": "webp",
                "AVIF": "avif",
                "GIF": "gif",
            }.get(im.format)
            if not ext:
                raise ValueError("Unsupported image format")
            quality = f"{im.width}x{im.height}"
            im.load()
        path = path.rename(path.with_suffix("." + ext))
        return publish(path, output, name or "Facebook", quality, item)


async def photo(context, item, name, output):
    guard(context)
    page = await context.new_page()
    watch_access(page)
    try:
        response = await page.goto(item.url, wait_until="domcontentloaded")
        if response and response.status in (408, 500, 502, 503, 504):
            raise TemporaryFailure(f"HTTP {response.status}")
        await check_access(page, response)
        previous = None
        stable = ambiguous = 0
        for _ in range(40):
            viewer = await page.evaluate(VIEWER, item.id)
            guard(page.context)
            stable = stable + 1 if viewer and viewer == previous else 0
            previous = viewer
            # A dialog can initially contain a different, untagged image.
            # Let it settle before accepting the fallback without an ID.
            if viewer and stable >= (1 if viewer["explicit"] else 4):
                break
            ambiguous = ambiguous + 1 if viewer == [] else 0
            if ambiguous >= 10:
                break
            await asyncio.sleep(0.4)
            await check_access(page)
        else:
            viewer = None
        await check_access(page)
        if parse_link(page.url) != item or not viewer:
            raise TemporaryFailure("Cannot confirm photo viewer and ID")
        choices = viewer["choices"]
        temporary = False
        for choice in choices:
            guard(page.context)
            url = choice["url"]
            if not image_host(url):
                continue
            res = await context.request.get(
                url, headers={"Referer": ROOT + "/"}, max_redirects=0, timeout=30000
            )
            try:
                if res.status == 429:
                    raise StopRun("Image server rate limit. Retry later.")
                if res.status in (401, 403):
                    raise StopRun("Image access denied. Check permissions before resuming.")
                if res.status in (408, 500, 502, 503, 504):
                    temporary = True
                if res.ok and res.headers.get("content-type", "").lower().startswith("image/"):
                    body = await res.body()
                    await check_access(page)
                    current = await page.evaluate(VIEWER, item.id)
                    guard(page.context)
                    if parse_link(page.url) != item or current != viewer:
                        raise TemporaryFailure("Photo changed during download")
                    break
            finally:
                await res.dispose()
        else:
            if temporary:
                raise TemporaryFailure("No valid direct image response")
            raise ValueError("No valid direct image response")
    finally:
        await page.close()
    # Finish asynchronous cleanup before publishing so cancellation cannot
    # interrupt the transition between file publication and history.finish.
    return await finish_transfer(save_image, body, name, item, output)


def check_dependencies():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MissingDependency(
                f"{tool} is required for Reels. Install FFmpeg and reopen the terminal."
            )
