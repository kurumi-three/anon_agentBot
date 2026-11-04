"""本地的全屏免打扰与截图排除规则，不识别游戏或厂商。"""
from __future__ import annotations

from dataclasses import dataclass

from personai.config import load_app_config
from personai.perception.active_window import ActiveWindow, get_active_window


@dataclass(frozen=True)
class PrivacyRules:
    fullscreen_dnd: bool = False
    excluded_processes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PrivacyState:
    pause_capture: bool = False
    hide_pet: bool = False
    reason: str = ""


def normalize_process(name: str) -> str:
    return str(name).replace("\\", "/").rsplit("/", 1)[-1].strip().casefold().removesuffix(".exe")


def load_privacy_rules(config: dict | None = None) -> PrivacyRules:
    config = load_app_config() if config is None else config
    section = config.get("privacy", {})
    if not isinstance(section, dict):
        section = {}
    names = section.get("excludedProcesses", [])
    names = names if isinstance(names, list) else []
    return PrivacyRules(
        fullscreen_dnd=section.get("fullscreenDoNotDisturb") is True,
        excluded_processes=tuple(dict.fromkeys(normalize_process(n) for n in names
            if isinstance(n, str) and normalize_process(n))),
    )


def evaluate_privacy(rules: PrivacyRules, window: ActiveWindow | None) -> PrivacyState:
    if not rules.fullscreen_dnd and not rules.excluded_processes:
        return PrivacyState()
    # 无法确认前台时暂停采集，不根据未知状态隐藏桌宠。
    if (window is None or (rules.excluded_processes and not window.process)
            or (rules.fullscreen_dnd and window.fullscreen is None)):
        return PrivacyState(pause_capture=True, reason="无法确认前台应用")
    fullscreen = rules.fullscreen_dnd and window.fullscreen
    excluded = normalize_process(window.process) in rules.excluded_processes
    return PrivacyState(
        pause_capture=fullscreen or excluded,
        hide_pet=fullscreen,
        reason="全屏免打扰" if fullscreen else "前台应用已排除截图" if excluded else "",
    )


def read_desktop_privacy() -> PrivacyState:
    rules = load_privacy_rules()
    # 全部关闭时不读取前台窗口，也不枚举进程。
    if not rules.fullscreen_dnd and not rules.excluded_processes:
        return PrivacyState()
    return evaluate_privacy(rules, get_active_window())


class CaptureExcludedError(PermissionError):
    """用户的截图排除设置拒绝采集此窗口。"""


def check_window_capture(process: str) -> None:
    rules = load_privacy_rules()
    if not rules.excluded_processes:
        return
    if not process:
        raise CaptureExcludedError("无法确认目标应用，已按截图排除设置暂停采集。")
    if normalize_process(process) in rules.excluded_processes:
        raise CaptureExcludedError("目标应用已加入截图排除列表，未读取窗口内容。")
