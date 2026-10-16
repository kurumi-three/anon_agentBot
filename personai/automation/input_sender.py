"""向目标窗口发送点击 / 按键（Windows SendMessage/PostMessage）。

为什么不用 pyautogui：
- 全局鼠标会抢焦点、点到别的窗口，零容忍要求下不可接受
- SendMessage 把消息直接投进目标 HWND 的队列，不移动系统光标

坐标约定：
- 调用方传入的 (x, y) 是相对「窗口外接矩形」左上角的像素
  （与 screen_capture / OCR bbox 同一套：都来自 GetWindowRect）
- 发送前用 ScreenToClient 转成客户区坐标（去掉标题栏/边框偏移）
- 再过 safety_guard；任一检查失败都不会发消息

限制：
- 部分全屏/ DirectInput 游戏忽略窗口消息，那种要另做注入（本阶段不做）
- 仅 Windows；非 Windows 直接返回错误
"""
from __future__ import annotations

import time
from typing import Optional

from personai.common.log import get_logger
from .safety_guard import SafetyError, get_safety_guard
from .types import WindowHandle
from . import window_control

_log = get_logger("automation.input_sender")

# win32 消息常量（避免强依赖 win32con 的完整导入路径）
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_CHAR = 0x0102
_MK_LBUTTON = 0x0001
_MK_RBUTTON = 0x0002

# 常用虚拟键
VK_CODES: dict[str, int] = {
    "space": 0x20,
    " ": 0x20,
    "return": 0x0D,
    "enter": 0x0D,
    "escape": 0x1B,
    "esc": 0x1B,
    "tab": 0x09,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
}


def _makelparam(x: int, y: int) -> int:
    """把客户区坐标打包成 lParam（低 16 位 x，高 16 位 y）。"""
    return (int(y) & 0xFFFF) << 16 | (int(x) & 0xFFFF)


def _to_client(window: WindowHandle, rel_x: int, rel_y: int) -> tuple[int, int]:
    """窗口外接矩形相对坐标 → 客户区坐标。"""
    import win32gui

    screen_x = window.x + int(rel_x)
    screen_y = window.y + int(rel_y)
    # ScreenToClient 接受 (hwnd, (x,y))，返回客户区坐标
    return win32gui.ScreenToClient(window.hwnd, (screen_x, screen_y))


def click_window(
    window: WindowHandle,
    x: int,
    y: int,
    *,
    button: str = "left",
    guard=None,
) -> None:
    """在窗口内点击。坐标相对窗口外接矩形左上角（与 OCR bbox 一致）。

    Raises:
        SafetyError: 被门控拒绝
        RuntimeError: win32 调用失败
    """
    if not window_control.available():
        raise RuntimeError("win32gui 不可用")

    g = guard if guard is not None else get_safety_guard()
    # 先用外接矩形坐标做越界检查（与 verify_click_safe 一致）
    ok, reason = g.check(window, client_x=int(x), client_y=int(y), operation="click")
    if not ok:
        g.record_failure(reason)
        raise SafetyError(reason)

    try:
        import win32gui

        cx, cy = _to_client(window, x, y)
        # 客户区也可能因边框换算后略越界；再夹一次到客户区
        left, top, right, bottom = win32gui.GetClientRect(window.hwnd)
        cw, ch = right - left, bottom - top
        if cw > 0 and ch > 0:
            cx = max(0, min(cx, cw - 1))
            cy = max(0, min(cy, ch - 1))

        lparam = _makelparam(cx, cy)
        if button == "right":
            down, up, mk = _WM_RBUTTONDOWN, _WM_RBUTTONUP, _MK_RBUTTON
        else:
            down, up, mk = _WM_LBUTTONDOWN, _WM_LBUTTONUP, _MK_LBUTTON

        # PostMessage 异步入队，不阻塞；比 SendMessage 更不易卡死调用方
        win32gui.PostMessage(window.hwnd, down, mk, lparam)
        time.sleep(0.03)
        win32gui.PostMessage(window.hwnd, up, 0, lparam)
        g.record_success()
        _log.info(
            "click %s on hwnd=%s title=%r at rel=(%s,%s) client=(%s,%s)",
            button,
            window.hwnd,
            window.title[:40],
            x,
            y,
            cx,
            cy,
        )
    except SafetyError:
        raise
    except Exception as exc:  # noqa: BLE001
        msg = f"发送点击失败: {type(exc).__name__}: {exc}"
        g.record_failure(msg)
        raise RuntimeError(msg) from exc


def send_key(
    window: WindowHandle,
    key: str,
    *,
    guard=None,
) -> None:
    """向窗口发送一次按键（keydown + keyup）。

    key: 虚拟键名（space/enter/escape/up/...）或单个字符（a-z, 0-9）。
    """
    if not window_control.available():
        raise RuntimeError("win32gui 不可用")

    g = guard if guard is not None else get_safety_guard()
    ok, reason = g.check(window, operation="key")
    if not ok:
        g.record_failure(reason)
        raise SafetyError(reason)

    vk = _resolve_vk(key)
    if vk is None:
        raise ValueError(f"无法识别按键: {key!r}")

    try:
        import win32gui

        # lParam 的扫描码等细节对多数游戏不关键；0 即可
        win32gui.PostMessage(window.hwnd, _WM_KEYDOWN, vk, 0)
        time.sleep(0.02)
        win32gui.PostMessage(window.hwnd, _WM_KEYUP, vk, 0xC0000001)
        g.record_success()
        _log.info("key %r vk=0x%02x on hwnd=%s title=%r", key, vk, window.hwnd, window.title[:40])
    except Exception as exc:  # noqa: BLE001
        msg = f"发送按键失败: {type(exc).__name__}: {exc}"
        g.record_failure(msg)
        raise RuntimeError(msg) from exc


def _resolve_vk(key: str) -> Optional[int]:
    raw = str(key or "").strip()
    if not raw:
        return None
    lower = raw.lower()
    if lower in VK_CODES:
        return VK_CODES[lower]
    # 单字符 a-z / 0-9
    if len(raw) == 1:
        ch = raw.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    # 允许直接传虚拟键码数字
    try:
        code = int(raw, 0)
        if 1 <= code <= 0xFE:
            return code
    except ValueError:
        pass
    return None
