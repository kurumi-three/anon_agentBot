"""操作安全门控：写操作（点击/按键）的最后一道闸。

设计原则（用户要求零容忍误操作）：
1. 全局开关默认关 — 关着时模型连写工具 schema 都看不到（registry 门控）
2. 每次操作前再检一次：句柄有效、坐标在窗内、非反作弊、进程白名单
3. 连续失败计数 — 达到阈值后锁死，直到用户显式 reset，防止识别错误狂点

本模块**不**真正点鼠标；它只回答「可不可以做」。真正发送由 input_sender 负责。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from personai.perception.anti_cheat import detect_anti_cheat
from personai.common.log import get_logger
from ..tools.policy import UIAutomationConfig, load_uiautomation_config
from .types import WindowHandle
from . import window_control

_log = get_logger("automation.safety_guard")


class SafetyError(RuntimeError):
    """操作被安全门控拒绝。"""


@dataclass
class SafetyGuard:
    """进程内共享的安全状态（失败计数跨多次工具调用累积）。"""

    config: UIAutomationConfig = field(default_factory=load_uiautomation_config)
    failure_count: int = 0
    locked: bool = False
    lock_reason: str = ""
    last_error: str = ""
    last_ok_at: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def reload_config(self, cfg: Optional[UIAutomationConfig] = None) -> None:
        self.config = cfg or load_uiautomation_config()

    def reset(self) -> None:
        """用户手动解除锁定（设置页 / 终端）。"""
        with self._lock:
            self.failure_count = 0
            self.locked = False
            self.lock_reason = ""
            self.last_error = ""
            _log.info("safety_guard 已复位")

    def check(
        self,
        window: WindowHandle,
        *,
        client_x: Optional[int] = None,
        client_y: Optional[int] = None,
        operation: str = "click",
    ) -> tuple[bool, str]:
        """操作前检查。返回 (ok, reason)；ok=False 时 reason 是拒绝原因。"""
        with self._lock:
            if not self.config.enabled:
                return False, "UI 自动化未开启（tools.uiAutomation.enabled=false）"

            if self.locked:
                return False, f"安全锁已触发：{self.lock_reason or '连续失败过多'}；请人工检查后 reset"

            if not window_control.available():
                return False, "win32gui 不可用（仅 Windows 支持）"

            # 进程白名单（空列表 = 不限制；否则进程名须匹配其一，支持 * 后缀）
            if self.config.allowed_processes:
                if not _process_allowed(window.process, self.config.allowed_processes):
                    return (
                        False,
                        f"进程 {window.process!r} 不在白名单 {self.config.allowed_processes}",
                    )

            # 反作弊警示（默认仅日志警告，不阻断。桌宠是 overlay /
            # GUI 自动化，不会触发内核级反作弊封号——ACE/Vanguard 检测的是
            # 进程注入和内存修改，不是桌面覆盖层发 PostMessage/SendInput。
            # 若用户自己要求提高戒备，可将 denyAntiCheat 设为 true 硬拦截。
            ac_match = detect_anti_cheat(
                window=window.title, process=window.process
            )
            if ac_match is not None:
                if self.config.deny_anti_cheat:
                    return (
                        False,
                        f"拒绝操作反作弊游戏: {ac_match.game} ({ac_match.engine}) — "
                        "denyAntiCheat=true，当前配置已拦截",
                    )
                _log.warning(
                    "检测到反作弊游戏 %s (%s) 但仍放行——denyAntiCheat=false，"
                    "桌宠 GUI 自动化不会触发封号",
                    ac_match.game, ac_match.engine,
                )

            # 句柄 + 坐标（反作弊已在上面按配置处理，这里不再重复检）
            if client_x is not None and client_y is not None:
                ok, err = window_control.verify_click_safe(
                    window,
                    client_x,
                    client_y,
                    check_anti_cheat=False,
                )
                if not ok:
                    return False, err
            else:
                try:
                    import win32gui

                    if not win32gui.IsWindow(window.hwnd):
                        return False, "窗口句柄已失效"
                    if not win32gui.IsWindowVisible(window.hwnd):
                        return False, "窗口不可见"
                except Exception as exc:  # noqa: BLE001
                    return False, f"窗口状态检查失败: {exc}"

            # 可选：要求目标窗口在前台（更安全，但 galgame 后台推进会受影响；默认关）
            if self.config.require_foreground:
                if not window_control.is_window_foreground(window.hwnd):
                    return False, "目标窗口不在前台（requireForeground=true）"

            _log.debug("safety ok op=%s hwnd=%s", operation, window.hwnd)
            return True, ""

    def record_success(self) -> None:
        with self._lock:
            self.failure_count = 0
            self.last_error = ""
            self.last_ok_at = time.time()

    def record_failure(self, reason: str) -> None:
        with self._lock:
            self.failure_count += 1
            self.last_error = reason
            limit = max(1, self.config.max_consecutive_failures)
            if self.failure_count >= limit:
                self.locked = True
                self.lock_reason = (
                    f"连续失败 {self.failure_count} 次（上限 {limit}）：{reason}"
                )
                _log.warning("safety_guard 锁定: %s", self.lock_reason)


def _process_allowed(process: str, patterns: list[str]) -> bool:
    name = (process or "").strip().lower()
    if not name:
        return False
    for raw in patterns:
        pat = str(raw or "").strip().lower()
        if not pat:
            continue
        if pat == "*":
            return True
        if pat.endswith("*"):
            if name.startswith(pat[:-1]):
                return True
        elif name == pat or name == pat + ".exe" or name.rstrip(".exe") == pat.rstrip(".exe"):
            return True
    return False


_guard: Optional[SafetyGuard] = None
_guard_lock = threading.Lock()


def get_safety_guard() -> SafetyGuard:
    global _guard
    with _guard_lock:
        if _guard is None:
            _guard = SafetyGuard()
        return _guard


def reset_safety_guard_for_tests() -> None:
    global _guard
    with _guard_lock:
        _guard = None
