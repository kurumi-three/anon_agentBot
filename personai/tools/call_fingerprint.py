"""Stable fingerprint of a tool call, ignoring host-reserved arguments (decision 0031).

Standard library only, so agent.tool_context can use it without importing
the tool policy core.
"""
from __future__ import annotations

import hashlib
import json

RESERVED = {'sandbox_permissions', 'justification'}


def fingerprint(call):
    payload = {'name': call.name, 'arguments': {key: value for key, value in call.arguments.items() if key not in RESERVED}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
