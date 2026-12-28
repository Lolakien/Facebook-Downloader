"""One-time relocation of verified legacy files. Preview by default."""

import argparse
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .history import FOLDERS, History, folder_key
from .legacy import read_legacy
from .model import Media

EXTENSIONS = {
    "reel": {".mp4", ".mkv", ".webm", ".mov"},
    "photo": {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif"},
}


@dataclass(frozen=True)
class Location:
    kind: str
    id: str
    profile: str
    path: str
    size: int

    @property
    def item(self):
        return Media(self.kind, self.id)

    @property
    def source(self):
        if not self.profile:
            return self.item
        return Media("reels_tab" if self.kind == "reel" else "photos", self.profile)

    def target_folder(self, root):
        base = root / f"Profile_{self.profile}" if self.profile else root
        return base / FOLDERS[self.kind]


def read_db(path):
    if path.is_symlink():
        raise OSError("Unsafe database location")
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def local_locations(root):
    for pattern in ("*/history.sqlite3", "Profile_*/*/history.sqlite3"):
        for path in root.glob(pattern):
            folder = path.parent
            if folder.name not in FOLDERS.values() or folder.resolve() != folder:
                continue
            profile = "" if folder.parent == root else folder.parent.name[8:]
            with read_db(path) as db:
                for kind, mid, filename, size in db.execute(
                    "SELECT kind,id,filename,size FROM media WHERE status='Completed'"
                ):
                    yield Location(kind, mid, profile, filename, size)


def read_locations(root):
    index = root / "global_index.sqlite3"
    if index.is_file():
        with read_db(index) as db:
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if (
                "settings" in tables
                and db.execute(
                    "SELECT 1 FROM settings WHERE key='initialized'"
                ).fetchone()
            ):
                if any(
                    db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                    for table in ("moves", "relocations")
                    if table in tables
                ):
                    print("An interrupted move is pending. Run --apply to recover it.")
                return [
                    Location(*r)
                    for r in db.execute(
                        "SELECT kind,id,profile,path,size FROM locations"
                    )
                ], {}
    locations = list(local_locations(root))
    known = {(r.kind, r.id) for r in locations}
    legacy = root / "history.sqlite3"
    unresolved = {}
    if legacy.is_file():
        if legacy.is_symlink():
            raise OSError("Unsafe legacy history location")
        _, files, unresolved = read_legacy(root, legacy)
        for source, entries in files.items():
            kind, profile = folder_key(source)
            for item, path in entries:
                if (kind, item.id) not in known:
                    locations.append(
                        Location(
                            kind,
                            item.id,
                            profile,
                            path.relative_to(root).as_posix(),
                            path.stat().st_size,
                        )
                    )
                    known.add((kind, item.id))
    return locations, unresolved


def plan(root, locations, reasons):
    by_path = {}
    for row in locations:
        if row.path and Path(row.path).name == row.path:
            by_path.setdefault(row.path, []).append(row)
    moves, held = [], []
    extensions = set().union(*EXTENSIONS.values())
    for src in sorted(root.iterdir()):
        if src.suffix.lower() not in extensions:
            continue
        if not src.is_file() and not src.is_symlink():
            continue
        rows = by_path.get(src.name, [])
        if len(rows) != 1:
            held.append((src, reasons.get(src, "missing or ambiguous history")))
            continue
        row = rows[0]
        if row.kind not in EXTENSIONS or src.suffix.lower() not in EXTENSIONS[row.kind]:
            held.append((src, "media type mismatch"))
            continue
        folder = row.target_folder(root)
        dest = folder / src.name
        if (
            folder.resolve() != folder
            or src.is_symlink()
            or not src.is_file()
            or not row.size
            or src.stat().st_size != row.size
        ):
            held.append((src, "unsafe path or file size mismatch"))
        elif dest.exists() or dest.is_symlink():
            held.append((src, "destination already exists"))
        else:
            moves.append(row)
    return moves, held


def move_without_overwrite(src, dst):
    if os.name == "nt":
        src.rename(dst)
    else:
        os.link(src, dst)


def complete_relocation(history, row, dst):
    src = history._path(row.kind, row.profile, row.path)
    dest = history._path(row.kind, row.profile, dst)
    if (
        src.parent != history.output
        or dest.parent != row.target_folder(history.output)
        or src.name != dest.name
    ):
        raise OSError("Invalid relocation paths")
    history._use(row.source)
    current = history.db.execute(
        """SELECT downloaded_at FROM local.media
        WHERE kind=? AND id=? AND filename=? AND size=? AND status='Completed'""",
        (row.kind, row.id, row.path, row.size),
    ).fetchone()
    index = history.db.execute(
        """SELECT 1 FROM locations
        WHERE kind=? AND id=? AND profile=? AND path=? AND size=?""",
        (row.kind, row.id, row.profile, row.path, row.size),
    ).fetchone()
    if not current or not index:
        raise ValueError("Cannot confirm relocation history")
    if not dest.exists():
        if not src.is_file() or src.stat().st_size != row.size:
            raise OSError("Cannot confirm source file")
        try:
            move_without_overwrite(src, dest)
        except OSError:
            if src.is_file() and not dest.exists() and not dest.is_symlink():
                with history.db:
                    history.db.execute(
                        "DELETE FROM relocations WHERE kind=? AND id=? AND profile=?",
                        (row.kind, row.id, row.profile),
                    )
            raise
    if not dest.is_file() or dest.stat().st_size != row.size or dest.is_symlink():
        raise OSError("Cannot validate relocated file")
    if src.exists():
        if not src.samefile(dest):
            raise FileExistsError(dest)
        src.unlink()
    with history.db:
        history._record(row.item, dest, current[0])
        history.db.execute(
            "DELETE FROM relocations WHERE kind=? AND id=? AND profile=?",
            (row.kind, row.id, row.profile),
        )


def recover_relocations(history):
    rows = history.db.execute(
        "SELECT kind,id,profile,src,size,dst FROM relocations"
    ).fetchall()
    for kind, mid, profile, src, size, dst in rows:
        complete_relocation(history, Location(kind, mid, profile, src, size), dst)


def relocate(history, row):
    dest = history.destination(row.source) / row.path
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    relative = dest.relative_to(history.output).as_posix()
    with history.db:
        history.db.execute(
            "INSERT INTO relocations VALUES(?,?,?,?,?,?)",
            (row.kind, row.id, row.profile, row.path, relative, row.size),
        )
    complete_relocation(history, row, relative)


def show_plan(root, moves, held, apply):
    for row in moves:
        print(
            f"{'MOVE' if apply else 'WOULD MOVE'} {row.path} -> {row.target_folder(root).relative_to(root) / row.path}"
        )
    for src, reason in held:
        print(f"KEEP {src.name}: {reason}")
    print(f"Planned={len(moves)} Held={len(held)}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Organize legacy root downloads without fetching media"
    )
    parser.add_argument("--output", type=Path, default=Path("downloads"))
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Move files and update histories. Default is read-only preview.",
    )
    args = parser.parse_args(argv)
    root = args.output.resolve()
    if not root.is_dir():
        parser.error("Output directory does not exist.")
    try:
        if not args.apply:
            locations, reasons = read_locations(root)
            moves, held = plan(root, locations, reasons)
            show_plan(root, moves, held, False)
            print("Preview only. No files or histories changed.")
            return 1 if held else 0
        with closing(History(root)) as history:
            locations = [
                Location(*r)
                for r in history.db.execute(
                    "SELECT kind,id,profile,path,size FROM locations"
                )
            ]
            moves, held = plan(root, locations, {})
            show_plan(root, moves, held, True)
            for row in moves:
                relocate(history, row)
            # Confirm both local records and global pointers after all moves.
            for row in moves:
                history._use(row.source)
                expected = (
                    (row.target_folder(root) / row.path).relative_to(root).as_posix()
                )
                saved = history.db.execute(
                    "SELECT filename FROM local.media WHERE kind=? AND id=?",
                    (row.kind, row.id),
                ).fetchone()
                if (
                    not saved
                    or saved[0] != expected
                    or not history.done(row.source, row.item)
                    or (root / row.path).exists()
                ):
                    raise OSError("Relocation verification failed")
            print(f"Moved={len(moves)} Held={len(held)} Verified={len(moves)}")
            return 1 if held else 0
    except KeyboardInterrupt:
        print("Stopped. Run --apply again to recover any interrupted relocation.")
        return 130
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(
            f"Migration stopped: {type(exc).__name__}: {exc}. Check the output folder and run --apply again."
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
