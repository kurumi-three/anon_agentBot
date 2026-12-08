"""Desktop privacy controls for the authenticated management UI."""
from __future__ import annotations

import psutil

from personai.common.runtime_status import load_runtime_status
from personai.perception.active_window import get_active_window
from personai.perception.desktop_privacy import normalize_process, read_desktop_privacy
from personai.perception.vision_watcher.config import load_config
from personai.platform_adapter import desktop


def applications() -> dict:
    if not desktop.available():
        return {"available": False, "items": []}
    items = {}
    for window in desktop.visible_windows():
        key = normalize_process(window.process)
        if key and key not in items:
            items[key] = {"process": window.process, "name": window.title[:160] or window.process}
    return {"available": True, "items": sorted(items.values(), key=lambda item: item["process"].casefold())}


def foreground_application() -> dict:
    window = get_active_window()
    if window is None or not window.process:
        raise ValueError("无法识别当前应用，请从应用列表选择或手动填写进程名。")
    return {"process": window.process, "name": window.title[:160] or window.process}


def capture_status() -> dict:
    if not load_config().get("vision_watcher", {}).get("enabled", False):
        return {"state": "disabled", "label": "后台屏幕感知未开启", "detail": "可在上方开启后台屏幕感知。"}
    runtime = load_runtime_status().get("vision_watcher")
    runtime = runtime if isinstance(runtime, dict) else {}
    # A status left by a previous desktop process must not imply live capture.
    pid, started = runtime.get("processId"), runtime.get("processStartedAt")
    live = False
    if type(pid) is int and pid > 0 and type(started) in (float, int):
        try:
            live = psutil.Process(pid).create_time() == started
        except psutil.Error:
            pass
    if not live:
        return {"state": "unavailable", "label": "屏幕感知尚未运行", "detail": "请启动或重启桌宠以应用设置。"}
    if not runtime.get("running"):
        return {"state": "unavailable", "label": "屏幕感知已停止", "detail": "请检查服务状态或重新开启屏幕感知。"}
    privacy = read_desktop_privacy()
    if privacy.pause_capture or runtime.get("paused"):
        return {"state": "paused", "label": "屏幕感知已暂停", "detail": privacy.reason or "正在等待感知服务恢复。"}
    if runtime.get("lastError"):
        return {"state": "error", "label": "屏幕感知遇到异常", "detail": "请在系统的服务状态中查看原因与重试情况。"}
    return {"state": "running", "label": "后台屏幕感知正在运行", "detail": "按采集间隔检查画面变化。"}
