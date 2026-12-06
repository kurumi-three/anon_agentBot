"""Thread-safe capability snapshot and command bus for controlling the desktop companion.

Lives in ``personai.common`` so both ``personai.tools`` / ``personai.prompts`` and
``personai.desktop`` can share live Live2D state without violating layer boundaries.
"""
from __future__ import annotations

import threading
from typing import Any

from personai.common import event_bus

COMPANION_COMMAND_EVENT = "companion.command"

_lock = threading.RLock()
_capabilities: dict[str, Any] = {"available": False}


def publish_companion_capabilities(caps: dict[str, Any]) -> None:
    """Publish the active desktop companion's current model, expressions, and toggles."""
    with _lock:
        _capabilities.clear()
        _capabilities.update(caps)
        _capabilities["available"] = bool(caps.get("available", True))


def clear_companion_capabilities() -> None:
    with _lock:
        _capabilities.clear()
        _capabilities["available"] = False


def get_companion_capabilities() -> dict[str, Any]:
    with _lock:
        return {
            key: (list(val) if isinstance(val, list) else val)
            for key, val in _capabilities.items()
        }


def dispatch_companion_command(command: dict[str, Any]) -> dict[str, Any]:
    """Send a control command to the live desktop PetWindow via the in-process event bus."""
    payload = dict(command)
    with _lock:
        if _capabilities.get("available"):
            toggles = list(_capabilities.get("toggles") or [])
            active = set(_capabilities.get("active_toggles") or [])
            if payload.get("reset_toggles"):
                active.clear()
            for item in payload.get("disable_toggles") or []:
                active.discard(str(item))
            for item in payload.get("enable_toggles") or []:
                if not toggles or str(item) in toggles:
                    active.add(str(item))
            if toggles:
                _capabilities["active_toggles"] = [t for t in toggles if t in active]
            if "scale" in payload and payload["scale"] is not None:
                _capabilities["scale"] = float(payload["scale"])
            if "half_body_dock" in payload and payload["half_body_dock"] is not None:
                _capabilities["half_body_dock"] = bool(payload["half_body_dock"])
    event_bus.publish(COMPANION_COMMAND_EVENT, payload, source="companion_control")
    return payload


def format_companion_prompt_section() -> str:
    """Compact dynamic prompt block describing what the live desktop pet can currently do."""
    caps = get_companion_capabilities()
    if not caps.get("available"):
        return ""
    if not caps.get("live2d"):
        return (
            "[桌宠身体控制] 当前桌宠在线（默认占位外观），可通过 `control_live2d` 控制动作"
            "（waving/cheerful/shy/serious）、头顶轻气泡（bubble）、缩放（scale）或半身贴任务栏（half_body_dock）。"
        )
    model_name = str(caps.get("model_name") or "Live2D")
    emotions = "、".join(caps.get("emotions") or []) or "开心、害羞、生气、难过、惊讶"
    expressions = "、".join(caps.get("expressions") or [])
    toggles = "、".join(caps.get("toggles") or [])
    active = "、".join(caps.get("active_toggles") or []) or "默认装扮"
    lines = [
        f"[桌宠 Live2D 身体控制] 当前立绘：{model_name}（可用 `control_live2d` 实时控制你的表情、动作手势、换装道具与尺寸状态）",
        f"- 情绪词（emotion）：{emotions}" + (f"；原生表情（expression）：{expressions}" if expressions else ""),
    ]
    if toggles:
        lines.append(f"- 装扮与道具开关（enable_toggles / disable_toggles）：{toggles}（当前已开启：{active}）")
    lines.append(
        "- 动作与头部手势（action）：waving(挥手)、cheerful(雀跃)、shy(害羞)、serious(认真)、"
        "nod(点头)、shake(摇头)、tilt(歪头)、bounce(轻跳)"
    )
    return "\n".join(lines)
