"""Galgame 自动游玩状态机。

分两层，边界刻意划在「要不要动手」这一步上：

- `decide_action()` — **纯函数**：给它当前状态与历史，返回下一步该做什么。
  不截图、不点击、不读配置，因此可以完整单测（真游戏跑不动也能验证逻辑）。
- `GalgamePlayer` — 有副作用的循环：截图 → OCR → 判定 → 调 decide_action →
  经 safety_guard 落到 input_sender。

选项决策交给外部注入的 `choose_fn`（通常接模型），本模块不直接调 LLM：
一是避免状态机和 provider 耦合，二是让测试能塞一个确定性的假决策器。

安全上继承 Phase 1 的全部门控（默认关闭、白名单、窗口坐标检查、连续失败锁定），
这里额外加三条自动游玩特有的保险：
  1. 卡死检测 → 暂停而不是乱点
  2. 每轮最小间隔 → 不会高频点击
  3. 最大轮数上限 → 不会真的无限跑下去
"""
from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from personai.common.log import get_logger
from . import galgame_detector, window_control
from .safety_guard import SafetyError, get_safety_guard
from personai.perception.ocr_service import OCRResult

from .types import ClickTarget, GameState

_log = get_logger("automation.player")

# 每轮之间的最小等待（秒）。galgame 不需要快，慢一点更像人、也更容错。
DEFAULT_INTERVAL_SECONDS = 2.0
# CG/过场额外多等一会儿再尝试跳过
CG_EXTRA_WAIT_SECONDS = 2.0
# 连续多少轮同一非交互状态判定卡死
STUCK_WINDOW = 10
# 单次运行最多推进多少轮（防跑飞；到顶会正常停止并说明原因）
DEFAULT_MAX_ROUNDS = 500


ActionKind = str  # "click" | "key" | "wait" | "pause" | "stop"


@dataclass(frozen=True)
class Action:
    """一步动作。target 仅在 kind == "click" 时有意义。"""

    kind: ActionKind
    target: Optional[ClickTarget] = None
    key: str = ""
    reason: str = ""
    wait_seconds: float = 0.0

    @property
    def is_terminal(self) -> bool:
        return self.kind in ("pause", "stop")


@dataclass
class PlayerStats:
    rounds: int = 0
    clicks: int = 0
    choices_made: int = 0
    state_history: list[GameState] = field(default_factory=list)
    stopped_reason: str = ""


def decide_action(
    state: GameState,
    metadata: dict,
    *,
    state_history: list[GameState],
    choose_fn: Optional[Callable[[list[str]], int]] = None,
) -> Action:
    """纯决策：当前状态 → 下一步动作。无副作用。

    Args:
        state: detect_game_state 的判定
        metadata: 同上返回的元数据（choices / continue_button）
        state_history: 含本轮在内的历史状态序列，用于卡死判断
        choose_fn: 选项决策器，收到选项文本列表返回下标；None 时选第一个

    Returns:
        Action；kind 为 pause/stop 时应停止循环
    """
    # 卡死优先于一切：宁可停下等人，也不要在未知界面乱点
    if galgame_detector.detect_stuck(state_history, window_size=STUCK_WINDOW):
        return Action(
            kind="pause",
            reason=f"连续 {STUCK_WINDOW} 轮停在 {state!r}，疑似卡死，暂停等人工介入",
        )

    if state == "choice":
        choices = metadata.get("choices") or []
        if not choices:
            return Action(kind="wait", reason="判定为选项但没拿到候选，等下一帧")
        texts = [str(text) for text, _ in choices]
        index = 0
        if choose_fn is not None:
            try:
                raw = choose_fn(texts)
                index = int(raw)
            except Exception as exc:  # noqa: BLE001
                _log.warning("选项决策器失败，回退选第一个: %s", exc)
                index = 0
        if not (0 <= index < len(choices)):
            _log.warning("决策下标越界 %s（共 %s 项），回退 0", index, len(choices))
            index = 0
        text, target = choices[index]
        return Action(
            kind="click",
            target=target,
            reason=f"选择第 {index + 1} 项：{text}",
        )

    if state == "dialogue":
        target = metadata.get("continue_button")
        if isinstance(target, ClickTarget):
            return Action(kind="click", target=target, reason="推进对话")
        return Action(kind="wait", reason="对话但无继续按钮坐标，等下一帧")

    if state == "cg":
        # 过场不点，先等——很多 galgame 的 CG 会自己走完
        return Action(
            kind="wait",
            reason="CG/过场，等它自己播",
            wait_seconds=CG_EXTRA_WAIT_SECONDS,
        )

    if state == "menu":
        # 菜单里绝不乱点：存档/读档/设置点错代价高（可能覆盖存档）
        return Action(
            kind="pause",
            reason="当前在菜单/存档界面，自动游玩不介入，暂停等人工处理",
        )

    return Action(kind="wait", reason=f"状态 {state!r} 未知，先观察一帧")


class GalgamePlayer:
    """自动游玩循环。构造不产生副作用，`run()` 才真正开始动。"""

    def __init__(
        self,
        window_title: str,
        *,
        choose_fn: Optional[Callable[[list[str]], int]] = None,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
        guard=None,
        commentary_agent=None,
        on_comment=None,
    ) -> None:
        self.window_title = str(window_title or "").strip()
        self.choose_fn = choose_fn
        self.interval_seconds = max(0.5, float(interval_seconds))
        self.max_rounds = max(1, int(max_rounds))
        self._guard = guard
        self._commentary = commentary_agent
        self._on_comment = on_comment
        self._last_frame_jpeg = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.stats = PlayerStats()

    # ── 生命周期 ──

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def start(self) -> bool:
        """后台线程启动循环。已在跑则返回 False。"""
        if self.running:
            return False
        self._stop_event.clear()
        self.stats = PlayerStats()
        self._thread = threading.Thread(
            target=self.run, name="galgame-player", daemon=True
        )
        self._thread.start()
        return True

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    # ── 主循环 ──

    def run(self) -> PlayerStats:
        """同步跑循环（供 start() 的线程调用，也可直接同步调用）。"""
        if not self.window_title:
            self.stats.stopped_reason = "未指定窗口标题；自动游玩必须显式指定目标窗口"
            _log.warning(self.stats.stopped_reason)
            return self.stats

        guard = self._guard if self._guard is not None else get_safety_guard()

        while not self._stop_event.is_set():
            if self.stats.rounds >= self.max_rounds:
                self.stats.stopped_reason = f"达到最大轮数 {self.max_rounds}，正常停止"
                break

            self.stats.rounds += 1
            window = window_control.find_window_by_title(self.window_title)
            if window is None:
                self.stats.stopped_reason = (
                    f"找不到标题匹配 {self.window_title!r} 的窗口（游戏关了？）"
                )
                break

            ok, reason = guard.check(window, operation="observe")
            if not ok:
                self.stats.stopped_reason = f"安全门控拒绝：{reason}"
                break

            from .screen_capture import CaptureExcludedError
            try:
                observation = self._observe(window)
            except CaptureExcludedError as exc:
                self.stats.stopped_reason = str(exc)
                break
            if observation is None:
                # 截图/OCR 失败不立即停：等一轮再试，连续失败会被卡死检测兜住
                self.stats.state_history.append("unknown")
                self._sleep(self.interval_seconds)
                continue

            state, metadata = observation
            self.stats.state_history.append(state)

            # 桌宠反馈：在该轮对状态机的客观动作做决策（选分支），
            # 顺带看要不要吐一句槽。只有"值得打扰桌宠"的帧才会调 LLM。
            commentary_choice = None
            comment = None
            if self._commentary is not None and self._commentary.enabled:
                frame_jpeg = self._last_frame_jpeg  # _observe 里缓存的本帧
                decision = self._commentary.maybe_decide(
                    state=state,
                    ocr_results=metadata.get("_ocr", []),
                    frame_jpeg_bytes=frame_jpeg,
                    choices=metadata.get("choices"),
                )
                if decision is not None:
                    commentary_choice = decision.choice
                    if decision.comment and self._on_comment is not None:
                        comment = decision.comment
                        self._on_comment(decision.comment)
            if comment and self._on_comment is not None:
                self._on_comment(comment)

            action = decide_action(
                state,
                metadata,
                state_history=self.stats.state_history,
                choose_fn=(self._choice_fn(commentary_choice) if commentary_choice is not None else self.choose_fn),
            )
            _log.info(
                "round=%s state=%s action=%s reason=%s",
                self.stats.rounds,
                state,
                action.kind,
                action.reason,
            )

            if action.is_terminal:
                self.stats.stopped_reason = action.reason
                break

            if action.kind == "click" and action.target is not None:
                try:
                    from .input_sender import click_window

                    click_window(
                        window,
                        action.target.x,
                        action.target.y,
                        guard=guard,
                    )
                    self.stats.clicks += 1
                    if state == "choice":
                        self.stats.choices_made += 1
                except SafetyError as exc:
                    self.stats.stopped_reason = f"点击被安全门控拒绝：{exc}"
                    break
                except Exception as exc:  # noqa: BLE001
                    _log.warning("点击失败（继续下一轮）: %s", exc)

            elif action.kind == "key" and action.key:
                try:
                    from .input_sender import send_key

                    send_key(window, action.key, guard=guard)
                except SafetyError as exc:
                    self.stats.stopped_reason = f"按键被安全门控拒绝：{exc}"
                    break
                except Exception as exc:  # noqa: BLE001
                    _log.warning("按键失败（继续下一轮）: %s", exc)

            self._sleep(self.interval_seconds + action.wait_seconds)

        if not self.stats.stopped_reason:
            self.stats.stopped_reason = "收到停止请求"
        _log.info(
            "自动游玩结束：轮数=%s 点击=%s 选择=%s 原因=%s",
            self.stats.rounds,
            self.stats.clicks,
            self.stats.choices_made,
            self.stats.stopped_reason,
        )
        return self.stats

    # ── 内部 ──

    def _choice_fn(self, fixed_index: int):
        """当桌宠已给出选定下标时，忽略原始 choose_fn，直接固定返回该下标。"""
        def _fixed(_texts):
            return fixed_index

        return _fixed

    def _observe(self, window) -> Optional[tuple[GameState, dict]]:
        """截图 + OCR + 状态判定；任一步失败返回 None。"""
        from personai.perception.ocr_service import get_ocr_service
        from .screen_capture import capture_window

        image = capture_window(window)
        if image is None:
            _log.warning("截取窗口失败: %r", window.title[:40])
            return None

        ocr_results: list[OCRResult] = get_ocr_service().extract_text(image)
        vision_summary = ""
        try:
            from personai.perception import context_provider

            vis = context_provider.read_vision_context()
            if vis:
                vision_summary = str(vis.get("summary") or "")
        except Exception:  # noqa: BLE001
            pass  # vision 只是辅助信号

        # 判定在截图像素空间做（与 OCR bbox 同源），再把点击点换算到窗口逻辑坐标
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
        # 缓存本帧 JPEG，供桌宠反馈层做 vision；OCR 全文一并传给桌宠
        self._last_frame_jpeg = self._encode_jpeg(image)
        metadata["_ocr"] = ocr_results
        return state, metadata

    @staticmethod
    def _encode_jpeg(image, max_side: int = 1024) -> Optional[bytes]:
        """把 PIL Image 缩放到 max_side 内并编码为 JPEG 字节。视屏图本层用。"""
        try:
            from PIL import Image

            img = image
            if max_side > 0:
                w, h = img.size
                scale = min(1.0, max_side / max(w, h))
                if scale < 1.0:
                    img = img.resize(
                        (max(1, int(w * scale)), max(1, int(h * scale))),
                        Image.LANCZOS,
                    )
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            return buf.getvalue()
        except Exception as exc:  # noqa: BLE001
            _log.debug("编码 JPEG 失败: %s", exc)
            return None

    def _sleep(self, seconds: float) -> None:
        """可被 stop() 立即打断的等待。"""
        self._stop_event.wait(max(0.0, seconds))
