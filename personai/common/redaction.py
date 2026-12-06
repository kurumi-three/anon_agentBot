"""Redact credentials and inline data in text."""
from __future__ import annotations

import re
from typing import Any

_CREDENTIAL = r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret(?:[_-]?key)?|private[_-]?key|authorization|cookie)"
_PAIR = re.compile(r"(?i)([\x22']?" + _CREDENTIAL + r"[\x22']?\s*[:=]\s*)(?:\x22[^\x22]*\x22|'[^']*'|[^\s,;}&]+)")


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "…[truncated]"


def redact_text(value: Any, *, secrets: tuple[str, ...] = (), limit: int | None = 1600, preserve_lines: bool = False) -> str:
    text = str(value or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
                  lambda m: "[REDACTED PRIVATE KEY]" + ("\n" * m[0].count("\n") if preserve_lines else ""), text, flags=re.S)
    text = re.sub(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", "[REDACTED AUTH]", text)
    text = re.sub(r"(?i)((?:https?|mysql|postgres(?:ql)?|redis|mongodb(?:\+srv)?)(?:\+[a-z0-9]+)?://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "[REDACTED KEY]", text)
    text = re.sub(r"(?i)data:[^\s,]+;base64,[A-Za-z0-9+/=]+", "[OMITTED DATA]", text)
    text = _PAIR.sub(lambda m: m[1] + "[REDACTED]" + ("\n" * (m[0].count("\n") - m[1].count("\n")) if preserve_lines else ""), text)
    return text if limit is None else _clip(text, limit)
