"""Canonical Facebook sources and Windows filenames."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

ROOT = "https://www.facebook.com"
HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com"}
TABS = {"reels_tab": "reel", "photos": "photo"}


@dataclass(frozen=True)
class Media:
    kind: str
    id: str

    @property
    def url(self):
        path = f"reel/{self.id}" if self.kind == "reel" else f"photo.php?fbid={self.id}"
        return f"{ROOT}/{path}"


def parse_link(url):
    """Accept only unambiguous Facebook IDs. Never reuse an input URL as a target."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme != "https" or p.netloc.lower() not in HOSTS:
        return None
    q = parse_qs(p.query, keep_blank_values=True)
    path = p.path.rstrip("/")
    if path == "/profile.php" and len(q.get("sk", [])) == 1:
        key, kind = "id", q["sk"][0]
        if kind not in TABS:
            return None
    elif path in ("/photo.php", "/photo"):
        key, kind = "fbid", "photo"
    elif match := re.fullmatch(r"/reels?/([0-9]{1,30})", path):
        return Media("reel", match[1])
    elif match := re.fullmatch(r"/[^/]+/photos/(?:[^/]+/)?([0-9]{1,30})", path):
        return Media("photo", match[1])
    elif match := re.fullmatch(
        r"/([a-zA-Z0-9]+(?:[.][a-zA-Z0-9]+)*)/(reels|photos)", path
    ):
        account, tab = match.groups()
        if len(account) > 64 or account.lower() in {
            "groups",
            "watch",
            "marketplace",
            "events",
            "pages",
            "profile.php",
            "reel",
            "reels",
            "photo",
            "photos",
            "stories",
            "share",
        }:
            return None
        return Media("photos" if tab == "photos" else "reels_tab", account.lower())
    else:
        return None
    values = q.get(key, [])
    if len(values) == 1 and re.fullmatch(r"[0-9]{1,30}", values[0]):
        return Media(kind, values[0])
    return None


def target_url(target):
    if target.kind in TABS:
        if not target.id.isdecimal():
            tab = "photos" if target.kind == "photos" else "reels"
            return f"{ROOT}/{target.id}/{tab}"
        return f"{ROOT}/profile.php?id={target.id}&sk={target.kind}"
    return target.url


def clean_name(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name)
    return " ".join(name.split())[:70].strip(" .") or "Facebook"
