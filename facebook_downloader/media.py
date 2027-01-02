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
from yt_dlp.utils import DownloadError

from .browser import MissingDependency, StopRun, check_access, guard, watch_access
from .events import report
from .model import ROOT, clean_name, parse_link
from .partial import ReelYoutubeDL as YoutubeDL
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
                ydl.expected_id = item.id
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
 if (dialogs.length > 1) return "multiple dialogs";
 const modal = dialogs[0];
 const root = modal || document.body;

 // Match the actual ID, never a substring of a query string or a CDN signature.
 function photoId(value) {
    let url;
    try { url = new URL(value, location.href); } catch { return null; }
    if (url.protocol !== 'https:' || url.username || url.password ||
        !['www.facebook.com','facebook.com','m.facebook.com'].includes(url.host)) return null;
    const ids = url.searchParams.getAll('fbid');
    if (/^\/photo(?:\.php)?\/?$/.test(url.pathname)) return ids.length === 1 ? ids[0] : null;
    const path = url.pathname.match(/^\/[^/]+\/photos\/(?:[^/]+\/)?(\d+)\/?$/);
    return path && (!ids.length || (ids.length === 1 && ids[0] === path[1])) ? path[1] : null;
 }
 if (photoId(location.href) !== expected) return "page ID mismatch";

 function filenameHint(value) {
    let url;
    try { url = new URL(value); } catch { return null; }
    if (!url.hostname.endsWith('.fbcdn.net')) return null;
    // A filename can corroborate an ID, but its numbers need not be Facebook photo IDs.
    return url.pathname.match(/\/\d+_(\d+)_\d+_[nos]\.(?:jpe?g|png|webp|avif)$/i)?.[1];
 }
 function sameImage(src, preview) {
    if (src === preview) return true;
    // Only ignore query parameters on the same static CDN image path.
    let a, b;
    try { a = new URL(src); b = new URL(preview); } catch { return false; }
    return a.hostname.endsWith('.fbcdn.net') && a.origin === b.origin &&
        a.pathname === b.pathname && /\.(?:jpe?g|png|webp|avif)$/i.test(a.pathname);
 }
 // Some standalone pages identify the visible image only in a Photo object.
 // Match an exact record and an already displayed source. Never fetch extra URLs.
 function photoSources() {
    const sources = new Set();
    for (const script of document.querySelectorAll('script[type="application/json"]')) {
        const text = script.textContent;
        if (!text.includes(expected) || !text.includes('"Photo"')) continue;
        try {
            JSON.parse(text, (_, obj) => {
                if (obj?.__typename === 'Photo' && String(obj.id) === expected) {
                    for (const field of ['image','photo_image','viewer_image','large_image']) {
                        const uri = obj[field]?.uri;
                        if (typeof uri === 'string') sources.add(uri);
                    }
                }
                return obj;
            });
        } catch { /* Ignore unrelated or incomplete JSON. */ }
    }
    return [...sources];
 }
 const candidates = [];
 let rejected = 0;
 for (const img of root.querySelectorAll('img')) {
    const r = img.getBoundingClientRect();
    if (Math.max(r.width,r.height)<180 || !r.width || !r.height ||
        r.right<=0 || r.left>=innerWidth || r.bottom<=0 || r.top>=innerHeight ||
        img.closest('[hidden],[aria-hidden="true"],[role="navigation"],[role="complementary"],[role="grid"],[role="banner"]') ||
        !img.checkVisibility({visibilityProperty:true, opacityProperty:true})) continue;
    const link = img.closest('a[href]');
    if (link && photoId(link.href) !== expected) continue;
    const src = img.currentSrc || img.src;
    const tag = img.closest('[data-fbid]')?.dataset.fbid;
    if (tag !== undefined && tag !== expected) {
        rejected++;
        continue;
    }
    candidates.push({img, src, explicit: tag === expected || !!link});
 }
 if (!candidates.length) return rejected ? "conflicting photo ID (data-fbid)" : "no visible photo";
 const meta = key => document.querySelector('meta[property="og:'+key+'"]')?.content;
 const canonical = meta('url') || document.querySelector('link[rel="canonical"]')?.href;
 const image = meta('image');
 const marked = candidates.filter(c => c.img.matches(
    '[data-imgperflogname="media_viewer_image"],[data-testid="theater-image"]'));
 let pool = candidates.filter(c => c.explicit);
 if (!pool.length) {
    if (canonical && photoId(canonical) !== expected) return "metadata ID mismatch";
    if (canonical && image)
        pool = candidates.filter(c => sameImage(c.src, image) || c.img.src === image);
    if (!pool.length && !(canonical && image) && marked.length) pool = marked;
    if (!pool.length) {
        const sources = photoSources();
        pool = candidates.filter(c => sources.some(url => sameImage(c.src, url)));
        if (!pool.length && canonical && image) return "metadata image mismatch";
        if (!pool.length && modal && !rejected && candidates.length === 1) pool = candidates;
        if (!pool.length) pool = candidates.filter(c => filenameHint(c.src) === expected);
        if (!pool.length) return "no photo ID or viewer marker";
    }
 }
 if (marked.length && !pool.some(c => marked.includes(c))) return "viewer and photo disagree";
 if (pool.length !== 1) return "multiple matching photos";
 const {img, src, explicit} = pool[0];
 if (img.closest('[aria-busy="true"]') || !img.complete ||
     !img.naturalWidth || !img.naturalHeight) return "photo loading";
 const choices = [{url:src,width:img.naturalWidth}];
 for (const part of img.srcset.split(',')) {
    const [url,w] = part.trim().split(/\s+/);
    const hint = filenameHint(url);
    if (/^\d+w$/.test(w) && (!hint || hint === filenameHint(src) || hint === expected))
        choices.push({url,width:parseInt(w)});
 }
 return {explicit, choices: choices.sort((a,b)=>b.width-a.width)};
}"""


async def confirmed_viewer(page, item):
    previous = None
    stable = 0
    for _ in range(40):
        viewer = await page.evaluate(VIEWER, item.id)
        guard(page.context)
        stable = stable + 1 if viewer == previous else 1
        previous = viewer
        if isinstance(viewer, dict):
            # An untagged placeholder can appear before the actual photo.
            if stable >= (2 if viewer["explicit"] else 5):
                await check_access(page)
                if parse_link(page.url) == item:
                    return viewer
                viewer = "page ID mismatch"
                break
        elif stable >= 10 and viewer not in (
            "no visible photo", "photo loading", "multiple dialogs"
        ):
            break
        await asyncio.sleep(0.4)
        await check_access(page)
    await check_access(page)
    reason = viewer if isinstance(viewer, str) else "viewer not stable"
    raise TemporaryFailure(f"Cannot confirm photo viewer and ID ({reason})")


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
        response = await page.goto(item.url + "&type=3", wait_until="domcontentloaded")
        if response and response.status in (408, 500, 502, 503, 504):
            raise TemporaryFailure(f"HTTP {response.status}")
        await check_access(page, response)
        viewer = await confirmed_viewer(page, item)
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
