"""Folder watching (ROADMAP Phase 9): notes files added, changed or removed in the folders the
user chose (VULCAN_WATCH_FOLDERS), in the Life Log.

It only lists files and compares their sizes and modification times; it never opens them.
It checks on a background thread every interval_seconds (polling, so no extra dependency and
nothing to install), skips hidden folders and the usual build folders, and ignores Vulcan's
own files, which change all the time (its database, search index and workspace).
"""

import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from vulcan.utils.logging import get_logger

logger = get_logger("folder_watch")

# Folders never looked into: version control, caches and dependencies.
SKIPPED_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "build", "dist"}
# The most files looked at per watched folder, so a huge folder can't stall the thread.
MAX_FILES = 20000
# The most file names listed in one Life Log entry.
NAMES_SHOWN = 5
# How many recent changes are kept in memory, for replies (see recent()).
RECENT_KEPT = 20

Snapshot = dict[str, tuple[int, int]]  # relative path -> (size, mtime_ns)


@dataclass
class Changes:
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def summary(self) -> str:
        parts = []
        for verb, names in (
            ("added", self.added),
            ("changed", self.changed),
            ("removed", self.removed),
        ):
            if names:
                shown = ", ".join(sorted(names)[:NAMES_SHOWN])
                more = len(names) - NAMES_SHOWN
                parts.append(f"{verb} {shown}" + (f" and {more} more" if more > 0 else ""))
        return "; ".join(parts)


def _inside(path: Path, folders: list[Path]) -> bool:
    return any(path == f or path.is_relative_to(f) for f in folders)


def snapshot(folder: Path, ignored: list[Path]) -> Snapshot:
    """Every file under folder (not in ignored), with its size and modification time."""
    files: Snapshot = {}
    for root, dirs, names in os.walk(folder):
        root_path = Path(root)
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".")
            and d not in SKIPPED_DIRS
            and not _inside(root_path / d, ignored)
        ]
        for name in names:
            path = root_path / name
            if name.startswith(".") or _inside(path, ignored):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue  # removed or locked since it was listed
            files[path.relative_to(folder).as_posix()] = (stat.st_size, stat.st_mtime_ns)
            if len(files) >= MAX_FILES:
                return files
    return files


def compare(before: Snapshot, after: Snapshot) -> Changes:
    return Changes(
        added=[p for p in after if p not in before],
        changed=[p for p in after if p in before and after[p] != before[p]],
        removed=[p for p in before if p not in after],
    )


def parse_folders(setting: str) -> list[Path]:
    """The folders in a VULCAN_WATCH_FOLDERS value that exist; the others are logged and left
    out."""
    folders = []
    for part in setting.split(os.pathsep):
        if not part.strip():
            continue
        path = Path(part.strip()).expanduser().resolve()
        if path.is_dir():
            folders.append(path)
        else:
            logger.warning(f"Not watching {part.strip()!r}: it isn't a folder.")
    return folders


class FolderWatcher:
    """Checks the folders every interval_seconds and reports what changed to `record`
    (folder, changes)."""

    def __init__(
        self,
        folders: list[Path],
        record: Callable[[Path, Changes], None],
        ignored: list[str] | None = None,
        interval_seconds: float = 30.0,
    ) -> None:
        self.folders = folders
        self.record = record
        self.ignored = [Path(p).expanduser().resolve() for p in ignored or []]
        self.interval_seconds = max(1.0, interval_seconds)
        self._snapshots: dict[Path, Snapshot] = {}
        # (time, folder, changes), newest last.
        self._recent: deque[tuple[float, Path, Changes]] = deque(maxlen=RECENT_KEPT)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> None:
        """One pass over every folder. The first pass only takes the snapshot."""
        for folder in self.folders:
            try:
                current = snapshot(folder, self.ignored)
            except OSError as e:
                logger.error(f"Couldn't look in watched folder {folder}: {e}")
                continue
            before = self._snapshots.get(folder)
            self._snapshots[folder] = current
            if before is None:
                continue
            changes = compare(before, current)
            if changes:
                self._recent.append((time.time(), folder, changes))
                self.record(folder, changes)

    def recent(self, within_seconds: float) -> list[tuple[float, Path, Changes]]:
        """The changes seen in the last within_seconds, newest first."""
        cutoff = time.time() - within_seconds
        return [r for r in reversed(self._recent) if r[0] >= cutoff]

    def start(self) -> None:
        def run() -> None:
            while not self._stop.is_set():
                try:
                    self.check()
                except Exception as e:  # The watcher must keep going.
                    logger.error(f"Folder watching failed: {e}")
                self._stop.wait(self.interval_seconds)

        self._thread = threading.Thread(target=run, name="folder-watch", daemon=True)
        self._thread.start()
        logger.info(f"Watching {len(self.folders)} folders for changed files.")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
