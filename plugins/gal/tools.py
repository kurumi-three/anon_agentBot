"""UI 自动化工具：只读的场景识别（常驻）与写操作（默认关闭）。

只读的 detect_game_state / ocr_extract_text 只截取自己的目标窗口做 OCR，
不切换前台窗口、没有系统副作用，随插件常驻注册——与写操作开关无关。

写操作（点击 / 按键）默认不注册：tools.uiAutomation.enabled 缺省 false，关着时
模型连 schema 都看不到。开启后仍受 safety_guard 三重检查 + 连续失败锁定约束。

注册入口分两个：register_read_only_automation_tools（无条件）与
maybe_register_uiautomation_tools（按配置）。两者都由工具表构建处调用，
场景工具因此不写进 tools/ 的通用内置集。
"""
from __future__ import annotations

from typing import Any

from personai.common.log import get_logger
from personai.tools.capabilities import ToolCapabilities
from personai.tools.policy import load_uiautomation_config
from personai.tools.types import ToolResult, ToolSpec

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


def _resolve_game_window(title_pattern: str):
    """按标题找窗口；没给标题就用前台窗口。返回 (window, error_text)。"""
    from . import window_control

    if not window_control.available():
        return None, "UI 自动化不可用：当前平台没有 win32gui（仅 Windows 支持）。"

    pattern = str(title_pattern or "").strip()
    if pattern:
        window = window_control.find_window_by_title(pattern)
        if window is None:
            return None, f"没有找到标题匹配 {pattern!r} 的可见窗口。"
        return window, ""

    window = window_control.get_foreground_window()
    if window is None:
        return None, "无法获取前台窗口。"
    return window, ""


def tool_detect_game_state(args: dict[str, Any]) -> ToolResult:
    """截取游戏窗口 → OCR → 启发式判定状态（对话/选项/CG/菜单）。"""
    from personai.perception import context_provider

    from . import galgame_detector
    from personai.perception.ocr_service import get_ocr_service
    from .screen_capture import CaptureExcludedError, CaptureNeedsForegroundError, capture_window_read_only

    window, error = _resolve_game_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    try:
        image = capture_window_read_only(window)
    except (CaptureExcludedError, CaptureNeedsForegroundError) as exc:
        return _err(str(exc))
    if image is None:
        return _err(f"截取窗口失败：{window.title!r}（{window.width}x{window.height}）")

    ocr_results = get_ocr_service().extract_text(image)
    vision_summary = ""
    try:
        vis = context_provider.read_vision_context()
        if vis:
            vision_summary = str(vis.get("summary") or "")
    except Exception:  # noqa: BLE001
        pass  # vision 只是辅助信号，拿不到就纯靠 OCR

    state, metadata = galgame_detector.detect_game_state(
        vision_summary,
        ocr_results,
        frame_width=image.width,
        frame_height=image.height,
    )
    metadata = galgame_detector.scale_targets_to_window(
        metadata,
        image_size=(image.width, image.height),
        window_size=(window.width, window.height),
    )

    lines = [
        f"窗口：{window.title!r}（{window.process}，{window.width}x{window.height}）",
        f"状态：{state}",
        f"OCR 文本块：{len(ocr_results)}",
    ]
    if not ocr_results:
        lines.append(
            "（OCR 没有识别到文字：可能 RapidOCR 未装好，或画面确实无文字）"
        )

    choices = metadata.get("choices") or []
    if choices:
        lines.append("候选选项（窗口相对坐标，可直接用于点击）：")
        for idx, (text, target) in enumerate(choices):
            lines.append(f"  [{idx}] {text}  → ({target.x}, {target.y})")

    button = metadata.get("continue_button")
    if button is not None:
        lines.append(f"继续按钮：({button.x}, {button.y}) — {button.description}")

    if vision_summary:
        lines.append(f"屏幕摘要（辅助）：{vision_summary[:200]}")

    return _ok("\n".join(lines))


def tool_ocr_extract_text(args: dict[str, Any]) -> ToolResult:
    """OCR 提取窗口（或其中一块区域）的文字，坐标以窗口左上角为原点。"""
    from personai.perception.ocr_service import get_ocr_service
    from .screen_capture import (
        CaptureExcludedError, CaptureNeedsForegroundError, capture_window_read_only, region_offset,
    )

    window, error = _resolve_game_window(args.get("window_title", ""))
    if window is None:
        return _err(error)

    region = args.get("region") if isinstance(args.get("region"), dict) else None
    try:
        image = capture_window_read_only(window, region=region)
    except (CaptureExcludedError, CaptureNeedsForegroundError) as exc:
        return _err(str(exc))
    if image is None:
        return _err(f"截取窗口失败：{window.title!r}")

    results = get_ocr_service().extract_text(image)
    if not results:
        return _ok(
            f"窗口 {window.title!r} 未识别到文字。"
            "（可能画面无文字，或 RapidOCR 不可用——见日志 perception.ocr_service）"
        )

    off_x, off_y = region_offset(region)
    lines = [f"窗口 {window.title!r} 识别到 {len(results)} 段文字（坐标相对窗口左上角）："]
    for item in results:
        x, y, w, h = item.bbox
        lines.append(
            f"- {item.text!r} conf={item.confidence:.2f} "
            f"bbox=({x + off_x}, {y + off_y}, {w}, {h})"
        )
    return _ok("\n".join(lines))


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


def register_read_only_automation_tools(registry: Any) -> None:
    """注册只读的场景工具。

    没有配置开关：这两个工具只截自己的窗口做 OCR，不改系统状态。
    """
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',), desktop=True),
            name="detect_game_state",
            description=(
                "识别当前游戏窗口的状态（对话/选项/CG/菜单/卡死）。"
                "结合 vision 摘要和 OCR 文字识别，返回状态类型和元数据（如选项列表）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "窗口标题正则（如 'DDLC'），省略时使用前台窗口",
                    },
                },
                "additionalProperties": False,
            },
            handler=tool_detect_game_state,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',), desktop=True),
            name="ocr_extract_text",
            description=(
                "OCR 提取屏幕区域的文字（返回文本+置信度+边界框）。"
                "用于识别游戏选项、按钮文字等。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "window_title": {
                        "type": "string",
                        "description": "窗口标题正则，省略时截取前台窗口",
                    },
                    "region": {
                        "type": "object",
                        "description": "截取区域 {x, y, width, height}（相对窗口），省略时全窗口",
                        "properties": {
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "width": {"type": "integer"},
                            "height": {"type": "integer"},
                        },
                    },
                },
                "additionalProperties": False,
            },
            handler=tool_ocr_extract_text,
        ),
        replace=True,
    )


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
