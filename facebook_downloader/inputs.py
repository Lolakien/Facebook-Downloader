"""Validate all sources before opening Chromium. Keep first occurrence order."""

from .model import TABS, parse_link


def load_targets(urls, filename=None):
    targets = {}

    def add(url, location):
        source = parse_link(url)
        if not source or source.kind not in TABS:
            raise ValueError(
                f"Expected a Facebook profile Reels or Photos tab URL at {location}. See README.md."
            )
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
