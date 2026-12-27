"""Validate all sources before opening Chromium. Keep first occurrence order."""

from urllib.parse import parse_qs, urlsplit

from .model import HOSTS, TABS, Media, parse_link


def expand_url(url):
    source = parse_link(url)
    if source:
        return [source]
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return []
    query = parse_qs(parts.query, keep_blank_values=True)
    ids = query.get("id", [])
    if (
        parts.scheme == "https"
        and parts.netloc.lower() in HOSTS
        and parts.path.rstrip("/") == "/profile.php"
        and "sk" not in query
        and len(ids) == 1
        and ids[0].isascii()
        and ids[0].isdigit()
        and len(ids[0]) <= 30
    ):
        return [Media(kind, ids[0]) for kind in TABS]
    return []


def load_targets(urls, filename=None):
    targets = {}

    def add(url, location):
        sources = expand_url(url)
        if not sources:
            raise ValueError(f"Unsupported Facebook URL at {location}. See README.md.")
        for source in sources:
            targets[source] = None

    for number, url in enumerate(urls, 1):
        add(url, f"argument {number}")
    if filename:
        try:
            with filename.open(encoding="utf-8-sig") as lines:
                for number, line in enumerate(lines, 1):
                    line = line.strip()
                    if line and not line.startswith("#"):
                        add(line, f"--input line {number}")
        except UnicodeDecodeError:
            raise ValueError("Save --input as UTF-8 text.") from None
    if not targets:
        raise ValueError("Supply a Facebook URL or a nonempty --input file.")
    return list(targets)
