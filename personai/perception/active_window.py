"""前台窗口探测：用 pywin32 同进程读标题与进程名。

在用户启用隐私规则或主动识别应用时本地读取，不落盘、不发 AI。
全屏按前台窗口客户区是否覆盖所在显示器判断，普通最大化不算全屏。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

try:
    import win32gui
    import win32api
    import win32process
    import psutil

    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False


@dataclass(frozen=True)
class ActiveWindow:
    title: str
    process: str
    fullscreen: bool | None = False


def available() -> bool:
    return _AVAILABLE


def is_fullscreen_window(hwnd: int) -> bool | None:
    """使用客户区而非带边框的外框，避免把最大化误判为全屏。"""
    try:
        if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return False
        if win32gui.GetClassName(hwnd) in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
            return False
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        x1, y1 = win32gui.ClientToScreen(hwnd, (left, top))
        x2, y2 = win32gui.ClientToScreen(hwnd, (right, bottom))
        monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, 2))["Monitor"]
        return x2 > x1 and y2 > y1 and all(abs(a - b) <= 2
            for a, b in zip((x1, y1, x2, y2), monitor))
    except Exception:
        return None


def get_active_window() -> Optional[ActiveWindow]:
    if not _AVAILABLE:
        return None
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        title = win32gui.GetWindowText(hwnd) or ""
        process = ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid:
            try:
                process = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return ActiveWindow(title=title, process=process, fullscreen=is_fullscreen_window(hwnd))
    except Exception:
        return None
