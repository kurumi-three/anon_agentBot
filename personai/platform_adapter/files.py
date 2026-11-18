"""File capability: the only place file tools touch the disk (decision 0022).

The callers (``read_file``, ``list_files``, ``search_workspace``,
``write_file``, ``edit_file``, ``save_document``, ``learn_skill``) resolve and
authorize a path first, through the session's policy; they hand this module a
resolved path and get bytes, text or a written file back. Everything that must
be done the same way every time lives here once:

- reads: a size limit, UTF-8 with replacement, binary detection;
- walks: skipped dependency and virtual-environment directories, cancellation;
- writes: exclusive creation, or a sibling temporary file then an atomic
  replace that keeps the file's mode; a failure leaves the original as it was.

Nothing here decides who may read or write what; that is the policy engine's
job, and these functions trust the path they are given.
"""
from __future__ import annotations

import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

# Directories list and search never enter (the set read_file's neighbours used
# before 0022): dependency trees, caches, PersonAI's own data, screenshot dumps.
SKIP_DIR_NAMES = frozenset({
    ".git", "node_modules", "venv", ".venv", "__pycache__", "dist", ".personai",
    "cdp-shots", "cdp-art-shots",
})
BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".exe", ".dll",
    ".pyd", ".so", ".dylib", ".bin", ".vrm", ".obj", ".mtl", ".fbx", ".wasm",
})
_BINARY_SAMPLE = 8192


@dataclass(frozen=True)
class FileInfo:
    size: int
    mtime_ns: int
    regular: bool


def info(path: Path) -> FileInfo:
    data = path.stat()
    return FileInfo(data.st_size, data.st_mtime_ns, stat.S_ISREG(data.st_mode))


_REPARSE_POINT = 0x400


def link_in_path(path: Path) -> Optional[Path]:
    """The first symlink or reparse point (a junction, for instance) on
    ``path`` or any of its parents, checked as written, before anything
    resolves it; None when there is none."""
    for item in [path, *path.parents]:
        try:
            status = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(status.st_mode) or getattr(status, "st_file_attributes", 0) & _REPARSE_POINT:
            return item
    return None


def exists(path: Path) -> bool:
    return path.exists()


def is_dir(path: Path) -> bool:
    return path.is_dir()


def is_file(path: Path) -> bool:
    return path.is_file()


def read_bytes(path: Path) -> bytes:
    return path.read_bytes()


def read_text(path: Path) -> str:
    """UTF-8 with replacement: file tools are for text, not binaries."""
    return path.read_text("utf-8", errors="replace")


def looks_binary(data: bytes) -> bool:
    return b"\0" in data[:_BINARY_SAMPLE]


def skip_dir(path: Path) -> bool:
    """A directory a walk does not enter: a dependency tree, a cache, or any
    Python virtual environment (it holds ``pyvenv.cfg``)."""
    return path.name in SKIP_DIR_NAMES or (path / "pyvenv.cfg").is_file()


def glob(root: Path, pattern: str) -> Iterator[Path]:
    """Entries under ``root`` matching ``pattern``; ``**`` makes it recursive."""
    if "**" in pattern:
        return root.rglob(pattern.split("**/")[-1] or "*")
    return root.glob(pattern)


def walk_text_files(root: Path, should_stop: Callable[[], bool] = lambda: False) -> Iterator[Path]:
    """Text files under ``root``. Skipped directories are pruned, never
    entered; the walk stops as soon as ``should_stop`` says so."""
    for current, dirs, files in os.walk(root):
        if should_stop():
            return
        base = Path(current)
        dirs[:] = sorted(name for name in dirs if not skip_dir(base / name))
        for name in sorted(files):
            item = base / name
            if item.suffix.lower() not in BINARY_SUFFIXES:
                yield item


def make_parents(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def remove_file(path: Path) -> None:
    """Delete ``path`` if it is there; a missing file is not an error."""
    path.unlink(missing_ok=True)


def create_exclusive(path: Path, data: bytes) -> FileInfo:
    """Create ``path`` with ``data``; fail with FileExistsError if anything is
    already there, a link included. Returns the new file's info."""
    make_parents(path)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        status = os.fstat(stream.fileno())
    return FileInfo(status.st_size, status.st_mtime_ns, True)


def replace_atomically(path: Path, data: bytes) -> None:
    """Write ``data`` to a sibling temporary file, then replace ``path`` with it,
    keeping the file's mode. On any failure the original stays and the
    temporary file is removed."""
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temporary = tempfile.mkstemp(prefix=".personai-edit-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_new_text(directory: Path, stem: str, suffix: str, text: str) -> Path:
    """Write ``text`` to ``directory/stem{suffix}``, or ``stem-1``, ``stem-2``...
    if taken; never overwrites. Returns the path written."""
    directory.mkdir(parents=True, exist_ok=True)
    counter = 0
    while True:
        name = f"{stem}{suffix}" if counter == 0 else f"{stem}-{counter}{suffix}"
        target = directory / name
        try:
            create_exclusive(target, text.encode("utf-8"))
            return target
        except FileExistsError:
            counter += 1


def read_limited(path: Path, limit: int) -> Optional[str]:
    """The file's text, or None when it is larger than ``limit`` bytes or
    cannot be read. For search: an unreadable file is skipped, not an error."""
    try:
        if path.stat().st_size > limit:
            return None
        return read_text(path)
    except OSError:
        return None
