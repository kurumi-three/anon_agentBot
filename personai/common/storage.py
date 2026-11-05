"""Durable JSON writes and process-local read/modify/write transactions."""
from __future__ import annotations

from collections import OrderedDict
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


# Cache file text, not mutable decoded objects or decrypted credentials.
# Stat validation catches ordinary edits/atomic replacements. TTL also bounds
# staleness for external writers that deliberately preserve all file metadata.
_CACHE_LIMIT = 64
_CACHE_MAX_BYTES = 1_048_576
_CACHE_TTL_SECONDS = 1.0
_cache_lock = threading.RLock()
_cache: OrderedDict = OrderedDict()


def _cache_key(path):
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _signature(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def invalidate_json_cache(path=None):
    with _cache_lock:
        if path is None:
            _cache.clear()
        else:
            _cache.pop(_cache_key(path), None)


def read_json(path: Path | str, *, cached: bool = True) -> Any:
    """Read JSON with bounded metadata caching; every caller owns its result.

    Errors/defaults are never cached. Use the caller's existing recovery policy.
    Independent decoding avoids shared mutation and expensive generic deepcopy.
    Atomic writers invalidate entries; file identity, timestamps and length detect
    external edits. Racing external writes are not cached.
    """
    path = Path(path)
    key = _cache_key(path)
    with _locks_guard:
        read_lock = _locks.setdefault('read:' + key, threading.RLock())
    with read_lock:
        try:
            signature = _signature(path)
            now = time.monotonic()
            with _cache_lock:
                entry = _cache.get(key) if cached else None
                if entry and entry[0] == signature and now - entry[1] < _CACHE_TTL_SECONDS:
                    _cache.move_to_end(key)
                    return json.loads(entry[2])
                _cache.pop(key, None)
            text = path.read_text(encoding='utf-8')
            value = json.loads(text)
            if cached and signature[2] <= _CACHE_MAX_BYTES and _signature(path) == signature:
                with _cache_lock:
                    _cache[key] = (signature, now, text)
                    while len(_cache) > _CACHE_LIMIT:
                        _cache.popitem(last=False)
            return value
        except Exception:
            with _cache_lock:
                _cache.pop(key, None)
            raise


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
        invalidate_json_cache(path)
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
            current = read_json(path)
        except FileNotFoundError:
            current = {}
        if not isinstance(current, dict):
            raise ValueError('配置文件必须是 JSON 对象')
        update(current)
        atomic_write_json(path, current)
        return current
