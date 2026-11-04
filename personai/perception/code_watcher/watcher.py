"""Watchdog handler for file changes."""

import os
import time
from pathlib import Path
from watchdog.events import FileSystemEventHandler, FileModifiedEvent, FileCreatedEvent, FileDeletedEvent


class ChangeRecord:
    __slots__ = ("path", "rel_path", "last_modified", "change_type", "old_size", "new_size")

    def __init__(self, path: str, rel_path: str, change_type: str, old_size: int = 0, new_size: int = 0):
        self.path = path
        self.rel_path = rel_path
        self.last_modified = time.time()
        self.change_type = change_type  # "modified" | "created" | "deleted"
        self.old_size = old_size
        self.new_size = new_size

    def to_dict(self) -> dict:
        lines_added = max(0, self.new_size - self.old_size) // 20 if self.change_type != "deleted" else 0
        lines_removed = max(0, self.old_size - self.new_size) // 20 if self.old_size > 0 else 0
        return {
            "path": self.path,
            "relPath": self.rel_path,
            "lastModified": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(self.last_modified)),
            "changeType": self.change_type,
            "linesAdded": lines_added,
            "linesRemoved": lines_removed,
        }


class CodeChangeHandler(FileSystemEventHandler):
    def __init__(self, watch_root: str, ignore_patterns: list[str]):
        self.watch_root = watch_root
        self.ignore_patterns = ignore_patterns
        self._changes: dict[str, ChangeRecord] = {}  # key = abs path
        self._sizes: dict[str, int] = {}  # previous file sizes

    def _should_ignore(self, path: str) -> bool:
        parts = Path(path).parts
        for pattern in self.ignore_patterns:
            if pattern in parts:
                return True
        # Only track text/code files
        ext = Path(path).suffix.lower()
        if ext in ("", ".exe", ".dll", ".so", ".dylib", ".png", ".jpg", ".jpeg",
                    ".gif", ".bmp", ".ico", ".woff", ".woff2", ".ttf", ".eot",
                    ".mp3", ".mp4", ".wav", ".avi", ".mkv", ".zip", ".tar",
                    ".gz", ".7z", ".rar", ".pdf", ".pyc", ".pyd", ".obj",
                    ".pdb", ".cache", ".lock", ".map"):
            return True
        return False

    def _record(self, path: str, change_type: str) -> None:
        if self._should_ignore(path):
            return
        abs_path = os.path.abspath(path)
        old_size = self._sizes.get(abs_path, 0)
        new_size = 0
        if change_type != "deleted":
            try:
                new_size = os.path.getsize(abs_path)
            except OSError:
                return
        self._sizes[abs_path] = new_size if change_type != "deleted" else 0
        rel_path = os.path.relpath(abs_path, self.watch_root)
        self._changes[abs_path] = ChangeRecord(
            path=abs_path,
            rel_path=rel_path.replace("\\", "/"),
            change_type=change_type,
            old_size=old_size,
            new_size=new_size,
        )

    def on_modified(self, event: FileModifiedEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "modified")

    def on_created(self, event: FileCreatedEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "created")

    def on_deleted(self, event: FileDeletedEvent) -> None:
        if not event.is_directory:
            self._record(event.src_path, "deleted")

    def drain(self) -> list[ChangeRecord]:
        """Return and clear all accumulated changes."""
        records = list(self._changes.values())
        self._changes.clear()
        return records
