"""Validate all sources before opening Chromium. Keep first occurrence order."""

from .model import TABS, Media, parse_link


def parse_target(text: str, location: str = "input") -> Media:
    """Validate one tab without echoing a pasted URL into an error message."""
    url = text.strip()
    single = len(url.split()) == 1 and url.lower().count("https://") == 1
    source = parse_link(url) if single else None
    if not source or source.kind not in TABS:
        raise ValueError(
            f"Expected a Facebook profile Reels or Photos tab URL at {location}. See README.md."
        )
    return source


def load_targets(urls, filename=None):
    targets = {}

    for number, url in enumerate(urls, 1):
        targets[parse_target(url, f"argument {number}")] = None
    if filename:
        try:
            with filename.open(encoding="utf-8-sig") as lines:
                for number, line in enumerate(lines, 1):
                    line = line.strip()
                    if line and not line.startswith("#"):
                        targets[parse_target(line, f"--input line {number}")] = None
        except UnicodeDecodeError:
            raise ValueError("Save --input as UTF-8 text.") from None
    if not targets:
        raise ValueError("Supply a Facebook URL or a nonempty --input file.")
    return list(targets)
