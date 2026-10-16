"""前台窗口探测：用 pywin32 同进程读标题与进程名。

Electron 版用 get-windows native 模块跨进程拿；Python 版直接同进程调 Win32 API。
反作弊检测始终读前台窗口（封号防护，与隐私开关无关），只本地比对、不落盘、不发 AI。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

try:
    import win32gui
    import win32process
    import psutil

    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False


@dataclass(frozen=True)
class ActiveWindow:
    title: str
    process: str


def available() -> bool:
    return _AVAILABLE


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
        return ActiveWindow(title=title, process=process)
    except Exception:
        return None
