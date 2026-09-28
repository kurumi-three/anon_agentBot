"""Durable JSON writes and process-local read/modify/write transactions."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable

APP_CONFIG_LOCK = threading.RLock()
_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}


@contextmanager
def json_transaction(path: Path | str):
    key = os.path.normcase(str(Path(path).resolve()))
    with _locks_guard:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        yield


def serialized_app_config(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with APP_CONFIG_LOCK:
            return function(*args, **kwargs)
    return wrapped


def replace_file(source: Path, destination: Path) -> None:
    """Retry only short-lived Windows sharing/access violations; keep old data."""
    for attempt in range(5):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if attempt == 4 or getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(0.025 * 2 ** attempt)


def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    path = Path(path)
    with json_transaction(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            replace_file(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def atomic_write_json(path: Path | str, data: Any, *, indent: int = 2,
                      ensure_ascii: bool = False, trailing_newline: bool = False) -> None:
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent, allow_nan=False)
    atomic_write_bytes(path, (text + ('\n' if trailing_newline else '')).encode('utf-8'))


def update_json(path: Path | str, update: Callable[[dict], Any]) -> dict:
    """Serialize a complete read/modify/write operation, preserving other fields."""
    path = Path(path)
    with json_transaction(path):
        try:
            current = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            current = {}
        if not isinstance(current, dict):
            raise ValueError('配置文件必须是 JSON 对象')
        update(current)
        atomic_write_json(path, current)
        return current
