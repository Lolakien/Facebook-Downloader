"""One-time, read-only import of the original root history."""

import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .model import TABS, Media, parse_link


def read_legacy(output, filename):
    # Only resume trusted grid scans. A file's actual profile folder takes
    # precedence over the old many-to-many list of tabs where its ID appeared.
    pending = defaultdict(dict)
    owners = defaultdict(set)
    files = defaultdict(list)
    unresolved = {}
    with closing(sqlite3.connect(filename.as_uri() + "?mode=ro", uri=True)) as old:
        tables = {
            row[0]
            for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not {"media", "sources"} <= tables:
            return pending, files, unresolved
        if "source_names" in tables:
            names = dict(old.execute("SELECT source,display_name FROM source_names"))
        else:
            names = {}
        for key, kind, mid, name in old.execute("""SELECT source,kind,id,name
                FROM sources JOIN media USING(kind,id) ORDER BY sources.rowid"""):
            source = parse_link(key.removeprefix("grid-v1:"))
            if not source or TABS.get(source.kind, source.kind) != kind:
                continue
            item = Media(kind, mid)
            if source.kind not in TABS and source != item:
                continue
            owners[item].add(source)
            if source == item or key.startswith("grid-v1:"):
                pending[source][item] = names.get(key) or name
        for kind, mid, name, relative, size in old.execute(
            "SELECT kind,id,name,filename,size FROM media WHERE filename IS NOT NULL"
        ):
            item = Media(kind, mid)
            path = output / relative
            if (
                kind not in {"reel", "photo"}
                or Path(relative).anchor
                or ".." in Path(relative).parts
            ):
                continue
            if path.parent == output:
                choices = owners[item]
                if len(choices) != 1:
                    unresolved[path] = "no unique source in old history"
                    continue
                source = next(iter(choices))
            else:
                folder = path.parent.parent
                if folder.parent != output or not folder.name.startswith("Profile_"):
                    continue
                source = Media(
                    "reels_tab" if kind == "reel" else "photos", folder.name[8:]
                )
                if (
                    path.parent
                    != output / folder.name / ("Reels" if kind == "reel" else "Photos")
                    or path.parent.resolve() != path.parent
                ):
                    continue
            if (
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_size == size
                and size > 0
            ):
                pending[source].setdefault(item, name)
                files[source].append((item, path))
            elif path.parent == output and path.exists():
                unresolved[path] = "file size or type does not match old history"
    return pending, files, unresolved


def import_legacy(history, filename):
    pending, files, unresolved = read_legacy(history.output, filename)
    for path, reason in unresolved.items():
        print(f"Legacy file {path.name}: {reason}. Original kept in place.")
    for source, records in pending.items():
        # Existing local records are authoritative if rebuilding the locator.
        history._use(source)
        with history.db:
            history.db.executemany(
                """INSERT OR IGNORE INTO local.media
                (kind,id,name,original_url,status) VALUES(?,?,?,?,'Pending')""",
                (
                    (item.kind, item.id, name, item.url)
                    for item, name in records.items()
                ),
            )
            for item, path in files[source]:
                if not history._locations(item):
                    date = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
                    history._record(item, path, date)
