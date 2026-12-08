"""系统通知：桌宠在你没看窗口时也能提醒一声（借鉴 HanaAgent notification-service）。

走托盘图标的气泡通知（Windows 10/11 原生通知中心）。托盘由 TrayController
持有，这里只借用它的 showMessage —— 托盘还没建好时静默丢弃，绝不抛。

开关：app-config `notifications.enabled`，默认 true。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from ..config import load_app_config
from personai.common.log import get_logger

_log = get_logger("services.notification")

# 标题/正文上限：Windows 通知本身会截断，先截一刀避免日志里刷长文
_TITLE_CLIP = 64
_BODY_CLIP = 240

_lock = threading.RLock()
_tray: Any = None


def register_tray(tray: Any) -> None:
    """TrayController 建好后登记进来（app.py 调用一次）。"""
    global _tray
    with _lock:
        _tray = tray


def notifications_enabled() -> bool:
    cfg = load_app_config().get("notifications")
    if not isinstance(cfg, dict):
        return True
    return bool(cfg.get("enabled", True))


def _clip(text: str, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def notify(title: str, body: str = "", *, force: bool = False,
           action: Optional[Callable[[], None]] = None) -> bool:
    """发一条系统通知。返回是否真的发出去了。

    force=True 用于用户显式要求的提醒（绕过 notifications.enabled）。
    """
    if not force and not notifications_enabled():
        return False
    clean_title = _clip(title, _TITLE_CLIP) or "PersonAI"
    clean_body = _clip(body, _BODY_CLIP)
    with _lock:
        tray = _tray
    if tray is None:
        _log.info("通知（托盘未就绪，仅记录）：%s %s", clean_title, clean_body)
        return False
    show = getattr(tray, "show_action_message" if action is not None else "show_message", None)
    if not callable(show):
        _log.warning("托盘不支持通知")
        return False
    try:
        if action is None:
            show(clean_title, clean_body)
        else:
            show(clean_title, clean_body, action)
    except Exception as exc:  # noqa: BLE001 — 通知失败绝不影响调用方
        _log.warning("发送通知失败: %s", exc)
        return False
    _log.info("已通知：%s", clean_title)
    return True


def reset_for_tests() -> None:
    global _tray
    with _lock:
        _tray = None
