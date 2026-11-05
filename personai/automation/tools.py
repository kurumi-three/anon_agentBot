"""UI 自动化写操作工具（点击 / 按键）。

默认不注册：tools.uiAutomation.enabled 缺省 false，关着时模型连 schema 都看不到。
开启后仍受 safety_guard 三重检查 + 连续失败锁定约束。
"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities

from typing import Any

from personai.common.log import get_logger
from ..tools.policy import load_uiautomation_config
from ..tools.types import ToolResult, ToolSpec

_log = get_logger("automation.tools")


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def _resolve_window(title_pattern: str):
    from . import window_control

    if not window_control.available():
        return None, "UI 自动化不可用：当前平台没有 win32gui（仅 Windows 支持）。"
    pattern = str(title_pattern or "").strip()
    if not pattern:
        return None, "window_title 不能为空（写操作必须明确目标窗口，禁止默默点前台）。"
    window = window_control.find_window_by_title(pattern)
    if window is None:
        return None, f"没有找到标题匹配 {pattern!r} 的可见窗口。"
    return window, ""


def tool_click_game_window(args: dict[str, Any]) -> ToolResult:
    """向游戏窗口发送一次点击（相对窗口坐标）。"""
    from .input_sender import click_window
    from .safety_guard import SafetyError, get_safety_guard

    cfg = load_uiautomation_config()
    if not cfg.enabled:
        return _err("UI 自动化未开启（tools.uiAutomation.enabled）")

    window, error = _resolve_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    try:
        x = int(args.get("x"))
        y = int(args.get("y"))
    except (TypeError, ValueError):
        return _err("x/y 必须是整数（相对窗口左上角的像素坐标）")

    button = str(args.get("button") or "left").strip().lower()
    if button not in ("left", "right"):
        return _err("button 只支持 left / right")

    # 刷新 guard 配置（用户可能刚改了 app-config）
    guard = get_safety_guard()
    guard.reload_config(cfg)

    try:
        click_window(window, x, y, button=button, guard=guard)
    except SafetyError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")

    return _ok(
        f"已向 {window.title!r}（{window.process}）发送 {button} 键点击，"
        f"相对坐标 ({x}, {y})。"
    )


def tool_send_game_key(args: dict[str, Any]) -> ToolResult:
    """向游戏窗口发送一次按键。"""
    from .input_sender import send_key
    from .safety_guard import SafetyError, get_safety_guard

    cfg = load_uiautomation_config()
    if not cfg.enabled:
        return _err("UI 自动化未开启（tools.uiAutomation.enabled）")

    window, error = _resolve_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    key = str(args.get("key") or "").strip()
    if not key:
        return _err("key 不能为空（如 space / enter / escape / a）")

    guard = get_safety_guard()
    guard.reload_config(cfg)

    try:
        send_key(window, key, guard=guard)
    except SafetyError as exc:
        return _err(str(exc))
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")

    return _ok(f"已向 {window.title!r} 发送按键 {key!r}。")


def maybe_register_uiautomation_tools(registry: Any) -> None:
    """仅当 tools.uiAutomation.enabled 时注册写工具。"""
    try:
        if not load_uiautomation_config().enabled:
            return
    except Exception:  # noqa: BLE001
        return

    registry.register(
        ToolSpec(capabilities=ToolCapabilities(desktop=True),
            name="click_game_window",
            description=(
                "向指定游戏窗口发送一次鼠标点击。"
                "坐标是相对窗口左上角的像素（与 detect_game_state / ocr_extract_text 返回的坐标同一套）。"
                "必须提供 window_title。"
                "受 tools.uiAutomation 门控：默认关闭；开启后仍检查进程允许列表、窗口坐标和连续失败锁定。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "目标窗口标题正则（必须，禁止默认点前台）",
                    },
                    "x": {"type": "integer", "description": "相对窗口左上角的 x 像素"},
                    "y": {"type": "integer", "description": "相对窗口左上角的 y 像素"},
                    "button": {
                        "type": "string",
                        "description": "left 或 right，默认 left",
                    },
                },
                "required": ["window_title", "x", "y"],
                "additionalProperties": False,
            },
            handler=tool_click_game_window,
            requires_confirmation=True,
            risk="high",
            strong_confirmation=True,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(desktop=True),
            name="send_game_key",
            description=(
                "向指定游戏窗口发送一次按键（space/enter/escape/方向键/单字符）。"
                "必须提供 window_title。受 tools.uiAutomation 门控。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "目标窗口标题正则（必须）",
                    },
                    "key": {
                        "type": "string",
                        "description": "按键名：space/enter/escape/up/down/left/right 或单字符",
                    },
                },
                "required": ["window_title", "key"],
                "additionalProperties": False,
            },
            handler=tool_send_game_key,
            requires_confirmation=True,
            risk="high",
            strong_confirmation=True,
        ),
        replace=True,
    )
    _log.info("已注册 UI 自动化写工具（click_game_window / send_game_key）")
