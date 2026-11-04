"""Shared release recovery for desktop-pet mouse gestures."""
from functools import lru_cache
import sys

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

ABORT_EVENTS = {QEvent.Type.Hide, QEvent.Type.Close, QEvent.Type.UngrabMouse,
                QEvent.Type.WindowDeactivate}


@lru_cache(maxsize=1)
def _windows_mouse_api():
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.GetAsyncKeyState.argtypes = [ctypes.c_int]
    api.GetAsyncKeyState.restype = ctypes.c_short
    api.GetSystemMetrics.argtypes = [ctypes.c_int]
    api.GetSystemMetrics.restype = ctypes.c_int
    return api


def left_button_down():
    # Qt caches the last delivered button state, so a lost release can leave it
    # stale too. Windows must query the actual button, including swapped mice.
    if sys.platform == 'win32':
        api = _windows_mouse_api()
        key = 0x02 if api.GetSystemMetrics(23) else 0x01  # SM_SWAPBUTTON
        return bool(api.GetAsyncKeyState(key) & 0x8000)
    return bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)


def end_drag(widget, position=None):
    active = getattr(widget, '_dragging', False)
    widget._dragging = False
    widget._moved = False
    widget._press_pos = None
    widget._no_button_ticks = 0
    # Clear state before releaseMouse: UngrabMouse may be delivered recursively.
    if QWidget.mouseGrabber() is widget:
        widget.releaseMouse()
    if active:
        widget._on_drag_window(position if position is not None else QCursor.pos(), None)


def abort_drag_event(widget, event):
    if event.type() in ABORT_EVENTS and getattr(widget, '_dragging', False):
        widget._suppress_next_click = False
        end_drag(widget)


def poll_drag_release(widget):
    if not getattr(widget, '_dragging', False) or left_button_down():
        widget._no_button_ticks = 0
        return
    widget._no_button_ticks = getattr(widget, '_no_button_ticks', 0) + 1
    if widget._no_button_ticks >= 3:
        widget._suppress_next_click = False
        end_drag(widget)
