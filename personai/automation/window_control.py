"""窗口控制层：查找窗口句柄、获取位置、安全验证。

基于 win32gui + psutil 实现，与 active_window.py 复用底层 API。
"""
from __future__ import annotations

import re
from typing import Optional

from personai.perception.anti_cheat import detect_anti_cheat
from personai.common.log import get_logger

try:
    import win32gui
    import win32process
    import psutil

    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False

from .types import WindowHandle

_log = get_logger("automation.window_control")


def available() -> bool:
    """检查 win32gui 是否可用（Windows 专有）。"""
    return _AVAILABLE


def _collect_visible_windows() -> list[WindowHandle]:
    """枚举所有可见、有标题、尺寸正常的顶层窗口。"""
    if not _AVAILABLE:
        return []

    found: list[WindowHandle] = []

    def enum_callback(hwnd: int, _param) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not title.strip():
            return True
        process = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                process = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            width = right - left
            height = bottom - top
        except Exception:  # noqa: BLE001
            return True
        if width > 0 and height > 0:
            found.append(
                WindowHandle(
                    hwnd=hwnd,
                    title=title,
                    process=process,
                    x=left,
                    y=top,
                    width=width,
                    height=height,
                )
            )
        return True

    try:
        win32gui.EnumWindows(enum_callback, None)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"枚举窗口失败: {e}")
        return []
    return found


def list_windows(*, min_width: int = 200, min_height: int = 200) -> list[WindowHandle]:
    """列出可见窗口（按面积降序，去重）。供探测脚本 / 设置页选用。"""
    raw = _collect_visible_windows()
    seen: set[tuple[str, str]] = set()
    out: list[WindowHandle] = []
    for w in raw:
        if w.width < min_width or w.height < min_height:
            continue
        key = (w.title, w.process)
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
    out.sort(key=lambda w: w.width * w.height, reverse=True)
    return out


def find_window_by_title(pattern: str) -> Optional[WindowHandle]:
    """按标题正则查找窗口（优先前台窗口）。

    Args:
        pattern: 窗口标题的正则表达式（如 "DDLC" 或 ".*三角洲.*"）

    Returns:
        WindowHandle 或 None（未找到）
    """
    if not _AVAILABLE:
        return None

    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        _log.warning(f"标题模式编译失败: {pattern} -> {e}")
        return None

    matches = [w for w in _collect_visible_windows() if regex.search(w.title)]
    if not matches:
        return None

    # 优先返回前台窗口
    try:
        foreground_hwnd = win32gui.GetForegroundWindow()
    except Exception:  # noqa: BLE001
        foreground_hwnd = 0
    for wh in matches:
        if wh.hwnd == foreground_hwnd:
            return wh
    return matches[0]


def get_window_handle(hwnd: int) -> Optional[WindowHandle]:
    """从 HWND 构造 WindowHandle（用于已知句柄的场景）。"""
    if not _AVAILABLE:
        return None

    try:
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return None

        title = win32gui.GetWindowText(hwnd) or ""
        process = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                process = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top

        return WindowHandle(
            hwnd=hwnd,
            title=title,
            process=process,
            x=left,
            y=top,
            width=width,
            height=height,
        )
    except Exception as e:  # noqa: BLE001
        _log.warning(f"获取窗口信息失败 hwnd={hwnd}: {e}")
        return None


def get_foreground_window() -> Optional[WindowHandle]:
    """当前前台窗口。用户没指定标题时的默认目标。"""
    if not _AVAILABLE:
        return None
    try:
        hwnd = win32gui.GetForegroundWindow()
    except Exception as exc:  # noqa: BLE001
        _log.warning("获取前台窗口失败: %s", exc)
        return None
    if not hwnd:
        return None
    return get_window_handle(hwnd)


def is_window_foreground(hwnd: int) -> bool:
    """检查窗口是否为前台窗口。"""
    if not _AVAILABLE:
        return False
    try:
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:  # noqa: BLE001
        return False


def verify_click_safe(
    window: WindowHandle,
    client_x: int,
    client_y: int,
    *,
    check_anti_cheat: bool = True,
) -> tuple[bool, str]:
    """验证点击操作是否安全（句柄 / 坐标 / 可选反作弊）。

    Args:
        window: 目标窗口
        client_x: 相对窗口外接矩形左上角的 x（与 OCR bbox 同一套）
        client_y: 相对窗口外接矩形左上角的 y
        check_anti_cheat: 是否拒绝内核级反作弊游戏（safety_guard 可按配置关掉）

    Returns:
        (is_safe, error_message) — is_safe=True 时可安全点击
    """
    # 1. 检查窗口句柄有效性
    if not _AVAILABLE:
        return False, "win32gui 不可用（非 Windows 平台）"

    try:
        if not win32gui.IsWindow(window.hwnd):
            return False, "窗口句柄已失效"
        if not win32gui.IsWindowVisible(window.hwnd):
            return False, "窗口不可见"
    except Exception as e:  # noqa: BLE001
        return False, f"窗口状态检查失败: {e}"

    # 2. 检查坐标在窗口外接矩形内
    if client_x < 0 or client_y < 0:
        return False, f"坐标为负数: ({client_x}, {client_y})"
    if client_x >= window.width or client_y >= window.height:
        return False, (
            f"坐标超出窗口范围: ({client_x}, {client_y}) >= "
            f"({window.width}, {window.height})"
        )

    # 3. 检查反作弊游戏（防封号；可由上层配置关闭）
    if check_anti_cheat:
        match = detect_anti_cheat(window=window.title, process=window.process)
        if match:
            return (
                False,
                f"拒绝操作反作弊游戏: {match.game} ({match.engine}) — 有封号风险",
            )

    return True, ""
