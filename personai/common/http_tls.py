"""Reuse the default verified TLS context across short-lived HTTP clients."""
from __future__ import annotations

import os
from pathlib import Path
import ssl
import threading

_default_lock = threading.Lock()
_default_source: tuple[str, int, int, int] | None = None
_default_context: ssl.SSLContext | None = None


def verified_ssl_context(*, trust_env: bool = True) -> ssl.SSLContext:
    """Match HTTPX certificate selection, with a shared default CA context.

    Explicit certificate paths are loaded on each call so edits take effect
    immediately. The default bundle is reloaded when its file metadata changes.
    Callers use the returned context for verification without modifying it.
    """
    if trust_env:
        if certificate_file := os.environ.get("SSL_CERT_FILE"):
            return ssl.create_default_context(cafile=certificate_file)
        if certificate_dir := os.environ.get("SSL_CERT_DIR"):
            return ssl.create_default_context(capath=certificate_dir)

    import certifi

    certificate_file = str(Path(certifi.where()).resolve())
    if os.environ.get("SSLKEYLOGFILE"):
        return ssl.create_default_context(cafile=certificate_file)
    stat = Path(certificate_file).stat()
    source = (certificate_file, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    global _default_source, _default_context
    with _default_lock:
        if _default_context is None or source != _default_source:
            context = ssl.create_default_context(cafile=certificate_file)
            _default_context, _default_source = context, source
        return _default_context
