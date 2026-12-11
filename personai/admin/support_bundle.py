"""One-click redacted troubleshooting bundle export for issue reporting.

Includes only environment metadata, runtime diagnostics, scrubbed config
structure, and redacted recent log tail. Explicitly excludes chat sessions,
memories, attachments, API keys, cookies, tokens, and secret files.
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import io
import json
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personai.common.diagnostics import load_runtime_diagnostics
from personai.common.redaction import redact_text
from personai.config import get_personai_dir, load_app_config

MAX_LOG_BYTES = 120_000
_SENSITIVE_KEY_RE = re.compile(
    r"(token|secret|key|password|passwd|cookie|sessdata|bili[_-]?jct|credential|authorization|auth)",
    re.IGNORECASE,
)
_OPTIONAL_MODULES = (
    "PySide6",
    "live2d",
    "sherpa_onnx",
    "edge_tts",
    "faiss",
    "pypdf",
    "websockets",
    "ddgs",
    "trafilatura",
    "mss",
    "PIL",
)


def _app_version() -> str:
    try:
        return importlib.metadata.version("personai-assistant")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _scrub_value(value: Any, *, key_name: str = "", secrets: tuple[str, ...] = ()) -> Any:
    if key_name and _SENSITIVE_KEY_RE.search(key_name):
        return "[REDACTED]" if value not in (None, "", False) else value
    if isinstance(value, dict):
        return {str(k): _scrub_value(v, key_name=str(k), secrets=secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item, secrets=secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets=secrets, limit=4000)
    return value


def _collect_known_secrets(data_dir: Path) -> tuple[str, ...]:
    found: list[str] = []
    token_file = data_dir / "agent-api-token"
    try:
        if token_file.is_file():
            token = token_file.read_text(encoding="utf-8", errors="ignore").strip()
            if len(token) >= 8:
                found.append(token)
    except OSError:
        pass
    for name in ("provider-secrets.json", "balance-secrets.json", "remote-pet-secrets.json", "decision-secrets.json"):
        path = data_dir / name
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        _harvest_strings(raw, found)
    return tuple(dict.fromkeys(s for s in found if len(s) >= 8))


def _harvest_strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        text = obj.strip()
        if len(text) >= 8 and not text.startswith("dpapi:"):
            out.append(text)
    elif isinstance(obj, dict):
        for v in obj.values():
            _harvest_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _harvest_strings(v, out)


def _recent_log_tail(data_dir: Path, secrets: tuple[str, ...]) -> tuple[str, str]:
    logs_dir = data_dir / "logs"
    if not logs_dir.is_dir():
        return "recent.log", "(no log directory found)\n"
    candidates = sorted(
        (p for p in logs_dir.iterdir() if p.is_file() and p.suffix in {".log", ".txt"}),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return "recent.log", "(no log files found)\n"
    latest = candidates[0]
    try:
        raw = latest.read_bytes()
    except OSError as exc:
        return latest.name, f"(failed to read log: {type(exc).__name__})\n"
    tail = raw[-MAX_LOG_BYTES:]
    text = tail.decode("utf-8", errors="replace")
    redacted = redact_text(text, secrets=secrets, limit=MAX_LOG_BYTES)
    return latest.name, redacted


def _provider_summary() -> list[dict[str, Any]]:
    try:
        from personai.common.settings_store import load_provider_settings

        settings = load_provider_settings()
    except Exception:  # noqa: BLE001
        return []
    out: list[dict[str, Any]] = []
    for item in settings.providers:
        out.append({
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "model": str(item.get("model") or ""),
            "protocol": str(item.get("protocol") or "openai"),
            "enabled": bool(item.get("enabled", True)),
            "selected": item.get("id") == settings.selected_provider_id,
            "contextWindow": item.get("contextWindow") or item.get("detectedContextWindow"),
        })
    return out


def build_support_bundle() -> tuple[str, bytes]:
    """Build an in-memory redacted diagnostics ZIP suitable for GitHub issues."""
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    filename = f"personai-diagnostics-{stamp}.zip"
    data_dir = get_personai_dir()
    secrets = _collect_known_secrets(data_dir)

    system_info = {
        "generatedAt": now.isoformat(),
        "appVersion": _app_version(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "portable": bool(getattr(sys, "frozen", False) and (Path(sys.executable).resolve().parent / "portable.flag").is_file()),
        "optionalModules": {mod: importlib.util.find_spec(mod) is not None for mod in _OPTIONAL_MODULES},
        "providers": _provider_summary(),
    }

    try:
        raw_diag = load_runtime_diagnostics()
    except Exception as exc:  # noqa: BLE001
        raw_diag = {"error": f"{type(exc).__name__}: {exc}"}
    diagnostics = _scrub_value(raw_diag, secrets=secrets)

    try:
        raw_cfg = load_app_config()
    except Exception as exc:  # noqa: BLE001
        raw_cfg = {"error": f"{type(exc).__name__}: {exc}"}
    redacted_cfg = _scrub_value(raw_cfg, secrets=secrets)

    log_name, log_text = _recent_log_tail(data_dir, secrets)
    readme = (
        "PersonAI Assistant Redacted Diagnostics Bundle\n"
        f"Generated: {now.isoformat()}\n\n"
        "Included:\n"
        "- system.json: version, OS, Python, installed optional extras, non-secret model list\n"
        "- diagnostics.json: runtime service & watcher diagnostics (redacted)\n"
        "- config-redacted.json: app-config.json with credential-like fields stripped\n"
        f"- logs/{log_name}: tail of the latest log file (max {MAX_LOG_BYTES} bytes, redacted)\n\n"
        "Excluded by design: API keys, tokens, cookies, chat history, memory databases, attachments.\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", readme)
        zf.writestr("system.json", json.dumps(system_info, ensure_ascii=False, indent=2) + "\n")
        zf.writestr("diagnostics.json", json.dumps(diagnostics, ensure_ascii=False, indent=2) + "\n")
        zf.writestr("config-redacted.json", json.dumps(redacted_cfg, ensure_ascii=False, indent=2) + "\n")
        zf.writestr(f"logs/{log_name}", log_text)
    return filename, buf.getvalue()
