"""Desktop capability: windows, input and capture (decision 0022, step 5).

The only place tools and plugins touch another program's window. Windows
only: every call goes through win32 (pywin32) and, for capture, mss. On any
other platform, or without pywin32, ``available()`` is False and callers
refuse; nothing falls back to a global mouse or keyboard.

Windows are described by ``Window`` (handle, title, process, outer rectangle
in physical pixels). Coordinates handed to ``post_click`` are relative to the
window's outer rectangle, the same space capture and OCR use.

What may be clicked, and when, is decided by the caller's safety guard and
the policy engine; this module only carries the request out.
"""
from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass
from typing import Iterator, Optional

try:
    import psutil
    import win32api
    import win32gui
    import win32process
    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False

# Window messages (values, not pywin32 imports).
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
MK_LBUTTON, MK_RBUTTON = 0x0001, 0x0002
PW_RENDERFULLCONTENT = 0x00000002
SW_RESTORE = 9


@dataclass(frozen=True)
class Window:
    hwnd: int
    title: str
    process: str
    x: int
    y: int
    width: int
    height: int


def available() -> bool:
    return _AVAILABLE


def make_dpi_aware() -> None:
    """Window rectangles, capture and client conversion in one pixel space
    (physical): without this, GetWindowRect returns logical pixels and mss
    physical ones, and clicks land out of the window. Failing because it was
    already set is fine."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
    except (AttributeError, OSError):
        pass


# --- windows ------------------------------------------------------------------

def _process_name(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid:
            return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return ""


def describe(hwnd: int, *, need_title: bool = False) -> Optional[Window]:
    """The window behind ``hwnd`` if it exists and is visible, else None."""
    if not _AVAILABLE:
        return None
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        return None
    title = win32gui.GetWindowText(hwnd) or ""
    if need_title and not title.strip():
        return None
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return Window(hwnd, title, _process_name(hwnd), left, top, right - left, bottom - top)


def visible_windows() -> Iterator[Window]:
    """Visible top-level windows with a title and a size."""
    if not _AVAILABLE:
        return iter(())
    handles: list[int] = []
    win32gui.EnumWindows(lambda hwnd, _param: handles.append(hwnd) or True, None)
    found = []
    for hwnd in handles:
        try:
            window = describe(hwnd, need_title=True)
        except Exception:  # noqa: BLE001 - a window that vanished mid-scan
            continue
        if window is not None and window.width > 0 and window.height > 0:
            found.append(window)
    return iter(found)


def foreground() -> int:
    """The foreground window's handle, 0 when there is none."""
    if not _AVAILABLE:
        return 0
    return int(win32gui.GetForegroundWindow() or 0)


def is_live(hwnd: int) -> bool:
    """The handle names an existing, visible window."""
    return window_state(hwnd) == "ok"


def window_state(hwnd: int) -> str:
    """``ok``, ``gone`` (the handle no longer names a window) or ``hidden``."""
    if not _AVAILABLE or not win32gui.IsWindow(hwnd):
        return "gone"
    return "ok" if win32gui.IsWindowVisible(hwnd) else "hidden"


def bring_to_front(hwnd: int) -> None:
    """Restore and raise ``hwnd``. SetForegroundWindow is only allowed for the
    foreground process; attaching this thread's input to the window's thread
    gets around that."""
    if not _AVAILABLE:
        return
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, SW_RESTORE)
    if win32gui.GetForegroundWindow() == hwnd:
        return
    cur_tid = win32api.GetCurrentThreadId()
    tgt_tid, _ = win32process.GetWindowThreadProcessId(hwnd)
    if cur_tid != tgt_tid:
        win32process.AttachThreadInput(cur_tid, tgt_tid, True)
    try:
        win32gui.SetForegroundWindow(hwnd)
        win32gui.BringWindowToTop(hwnd)
    finally:
        if cur_tid != tgt_tid:
            win32process.AttachThreadInput(cur_tid, tgt_tid, False)


# --- input ----------------------------------------------------------------------

def _lparam(x: int, y: int) -> int:
    return (int(y) & 0xFFFF) << 16 | (int(x) & 0xFFFF)


def post_click(window: Window, rel_x: int, rel_y: int, *, button: str = "left") -> tuple[int, int]:
    """Post a click into ``window``'s message queue at (rel_x, rel_y) from
    its outer rectangle; the system cursor does not move. Returns the client
    coordinates used (clamped into the client area)."""
    cx, cy = win32gui.ScreenToClient(window.hwnd, (window.x + int(rel_x), window.y + int(rel_y)))
    left, top, right, bottom = win32gui.GetClientRect(window.hwnd)
    cw, ch = right - left, bottom - top
    if cw > 0 and ch > 0:
        cx = max(0, min(cx, cw - 1))
        cy = max(0, min(cy, ch - 1))
    lparam = _lparam(cx, cy)
    if button == "right":
        down, up, mk = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
    else:
        down, up, mk = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON
    # PostMessage queues asynchronously and never blocks the caller.
    win32gui.PostMessage(window.hwnd, down, mk, lparam)
    time.sleep(0.03)
    win32gui.PostMessage(window.hwnd, up, 0, lparam)
    return cx, cy


def post_key(window: Window, vk: int) -> None:
    """Post one key press (down and up) for virtual key ``vk``."""
    win32gui.PostMessage(window.hwnd, WM_KEYDOWN, vk, 0)
    time.sleep(0.02)
    win32gui.PostMessage(window.hwnd, WM_KEYUP, vk, 0xC0000001)


# --- capture ---------------------------------------------------------------------

def capture_screen_box(left: int, top: int, width: int, height: int):
    """A screen area as a PIL image (mss); None without the dependencies."""
    try:
        import mss
        from PIL import Image
    except ImportError:
        return None
    with mss.mss() as sct:
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def printwindow_available() -> bool:
    """Back-buffer capture needs win32ui, which needs the VC++ MFC runtime."""
    try:
        import win32ui  # noqa: F401
    except Exception:  # noqa: BLE001 - ImportError or a DLL load failure
        return False
    return True


def capture_window_buffer(hwnd: int):
    """The window's own buffer as a PIL image (PrintWindow): works behind
    other windows, but DirectX content may come out black. None when it
    cannot be captured. GDI handles are always released."""
    try:
        import win32ui
        from PIL import Image
    except Exception:  # noqa: BLE001
        return None
    if not is_live(hwnd):
        return None
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    hdc = mfc_dc = save_dc = bitmap = None
    try:
        hdc = win32gui.GetWindowDC(hwnd)
        if not hdc:
            return None
        mfc_dc = win32ui.CreateDCFromHandle(hdc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT)
        if result != 1:
            # Older programs may need the call without the flag.
            result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
        if result != 1:
            return None
        info = bitmap.GetInfo()
        bits = bitmap.GetBitmapBits(True)
        return Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bits, "raw", "BGRX", 0, 1)
    finally:
        for release in (lambda: bitmap.DeleteObject() if bitmap is not None else None,
                        lambda: save_dc.DeleteDC() if save_dc is not None else None,
                        lambda: mfc_dc.DeleteDC() if mfc_dc is not None else None,
                        lambda: win32gui.ReleaseDC(hwnd, hdc) if hdc is not None else None):
            try:
                release()
            except Exception:  # noqa: BLE001 - best effort; never leak past the others
                pass


def reveal_in_file_manager(path) -> None:
    """Highlight an existing local file in Windows Explorer without executing it."""
    import os
    import subprocess
    from pathlib import Path

    resolved = os.fspath(Path(path).resolve())
    if os.name == "nt":
        subprocess.Popen(["explorer.exe", f"/select,{resolved}"])
    else:
        raise OSError("当前系统不支持打开文件管理器定位")


def open_with_default_app(path) -> None:
    """Open an existing local file with the desktop shell's default handler."""
    import os
    from pathlib import Path

    resolved = os.fspath(Path(path).resolve())
    if hasattr(os, "startfile"):
        os.startfile(resolved)
    else:
        raise OSError("当前系统不支持默认应用打开")


_SHELL_WINDOW_CLASSES = frozenset({
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "TaskListThumbnailWnd",
    "NotifyIconOverflowWindow",
})


def is_foreground_fullscreen(*, ignore_pids: Optional[set[int]] = None) -> bool:
    """Return True when another Windows foreground app occupies a full monitor.

    Combines ``SHQueryUserNotificationState`` (Direct3D games, presentations)
    with a foreground-rect check against its monitor bounds (borderless games
    and fullscreen browser video), while ignoring desktop shells and ``ignore_pids``.
    Always returns False on non-Windows platforms.
    """
    import sys

    if sys.platform != "win32":
        return False

    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        ignored = ignore_pids or set()
        if hwnd:
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value and int(pid.value) in ignored:
                return False

            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value in _SHELL_WINDOW_CLASSES:
                return False

        try:
            state = ctypes.c_int(0)
            if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
                if state.value in (2, 3, 4):  # QUNS_BUSY / D3D_FULL_SCREEN / PRESENTATION_MODE
                    return True
        except (AttributeError, OSError):
            pass

        if not hwnd or user32.IsIconic(hwnd):
            return False

        class _MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if not monitor:
            return False
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False

        m = info.rcMonitor
        mon_w = m.right - m.left
        mon_h = m.bottom - m.top
        win_w = rect.right - rect.left
        win_h = rect.bottom - rect.top
        if mon_w <= 0 or mon_h <= 0:
            return False
        return (
            rect.left <= m.left + 2
            and rect.top <= m.top + 2
            and rect.right >= m.right - 2
            and rect.bottom >= m.bottom - 2
            and win_w >= mon_w - 4
            and win_h >= mon_h - 4
        )
    except Exception:  # noqa: BLE001 - best-effort desktop state probe
        return False
