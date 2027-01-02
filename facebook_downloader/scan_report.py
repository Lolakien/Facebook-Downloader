"""Shared export and coverage messages for GUI and CLI scans."""

from datetime import datetime

COVERAGE_WARNINGS = {
    "idle": "No new links, coverage uncertain",
    "stalled": "Scan stalled, partial results",
    "grid-end": "Next section visible, coverage uncertain",
}


def scan_note(reason):
    if reason == "limit":
        return " · Limit reached"
    if reason in COVERAGE_WARNINGS:
        return " · " + COVERAGE_WARNINGS[reason]
    return ""


def export_scan(history, source, records):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    filename = f"{source.kind}-{source.id}-{stamp}.txt"
    with (history.output / filename).open("x", encoding="utf-8") as dest:
        dest.writelines(item.url + "\n" for item, _ in records)
    print(f"Local URL list: {filename}")
