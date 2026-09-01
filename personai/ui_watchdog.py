"""GUI 线程卡死看门狗。

桌宠是置顶窗口:GUI 线程一旦卡在原生调用里(显卡驱动、阻塞 IO、嵌套事件
循环),Windows 既无法重绘它、点击也无处可去 —— 它盖住的那片屏幕会跟着
一起废掉。用户看到的是「那一片区域的软件都有问题」,而日志里一片干净。

难点在于:卡的是 GUI 线程,所以任何 Qt 定时器/信号都跟着一起卡,自己抓不了
自己的现场。这里用一个独立 daemon 线程盯 GUI 线程的心跳,超时就把**主线程
的调用栈**打进日志——那行栈直接指出卡在哪一句。

只诊断、不自愈:强杀一个卡在驱动里的进程救不回什么,而真正的修复取决于
栈里卡在哪。
"""
from __future__ import annotations

import hashlib
import sys
import threading
import time
import traceback
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal

from .log import get_logger

_log = get_logger("ui_watchdog")

# GUI 线程每这么久打一次心跳
HEARTBEAT_MS = 500
# 超过这么久没心跳就判定卡死。取 5 秒:正常操作(建窗、加载模型)不会这么久,
# 而用户能感知的「卡住」远不止 5 秒。
STALL_SECONDS = 5.0

# 画面陈旧判定:连续这么多次采样,应用一直在出新帧、屏幕像素却纹丝不动。
# 有「画面内容确实变过」佐证时用这个短窗口(约 2 秒)。
STALE_SAMPLES = 2
# 拿不到佐证(签名为空或恰好没变)时用这个长窗口。不能因为拿不到佐证就永远
# 不报——实测那样会把真卡住整个漏掉。半身像即使静止也会眨眼,连续 5 秒
# 一个像素都不变基本只可能是表面陈旧。
STALE_SAMPLES_NO_PROOF = 5
# 这段时间内至少要画出这么多帧,才有资格谈「画了却没提交」
STALE_MIN_FRAMES = 15


class UiStallWatchdog(QObject):
    """盯着 GUI 线程的心跳,卡住时把主线程调用栈打进日志。

    另外盯两件事:
    - 立绘的渲染循环:进程活着不等于立绘在动——定时器被停掉、控件被判定隐藏,
      都会让渲染循环整个不跑,而「渲染失败」计数仍然是 0。
    - **画面有没有真的提交到屏幕**:截桌宠自己所在的那块屏幕,和上一次比对。
      应用一直在出新帧、屏幕却纹丝不动,就是分层窗口的表面陈旧了。这个故障
      在开发机上复现不出来(取决于显示器缩放、拖动、休眠等环境因素),所以
      让它在用户机器上自己发现、自己修,并留下日志。
    """

    #: 检测到画面陈旧。跨线程发给 GUI 线程去强制重新提交(Qt 自动排队)。
    surface_stale = Signal()

    def __init__(
        self,
        stall_seconds: float = STALL_SECONDS,
        sprite_liveness=None,
    ) -> None:
        super().__init__()
        self._stall_seconds = max(1.0, float(stall_seconds))
        self._sprite_liveness = sprite_liveness
        self._last_beat = time.monotonic()
        self._gui_thread_id = threading.get_ident()
        self._timer: Optional[QTimer] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._reported = False
        self._sprite_reported = False
        self._last_frames = -1
        self._frames_since = 0.0
        # 画面陈旧检测的滚动状态
        self._last_shot = None
        self._last_shot_frames = -1
        self._last_shot_sig = ""
        self._stale_rounds = 0
        self._repairs = 0
        self._last_pose_signature = ""
        self._last_image_signature = ""
        self._pose_since = 0.0
        self._image_since = 0.0
        self._signature_reported = False

    def start(self) -> None:
        """在 GUI 线程上调用——它会记下当前线程 id 作为被监视对象。"""
        if self._thread is not None:
            return
        self._gui_thread_id = threading.get_ident()
        self._last_beat = time.monotonic()
        self._stop.clear()

        self._timer = QTimer()
        self._timer.setInterval(HEARTBEAT_MS)
        self._timer.timeout.connect(self._beat)
        self._timer.start()

        self._thread = threading.Thread(
            target=self._watch, name="ui-stall-watchdog", daemon=True
        )
        self._thread.start()
        _log.info("GUI 卡死看门狗已启动(阈值 %.0f 秒)", self._stall_seconds)

    def _beat(self) -> None:
        self._last_beat = time.monotonic()
        if self._reported:
            self._reported = False
            _log.info("GUI 线程已恢复响应")

    def _watch(self) -> None:
        # 自己在独立线程上,GUI 卡死时照样能跑
        while not self._stop.wait(1.0):
            self._check_gui()
            self._check_sprite()
            self._check_screen()

    def _check_screen(self) -> None:
        """截桌宠自己那块屏幕,判断画出来的帧到底有没有提交到屏幕。

        这是唯一能在**用户机器上**捕获这个故障的手段:它取决于显示器缩放、
        窗口移动、休眠等环境因素,开发机上复现不出来。发现后发信号让 GUI
        线程强制重新提交 —— 与其追根因,不如让它自己纠正。
        """
        if self._sprite_liveness is None:
            return
        try:
            snap = self._sprite_liveness() or {}
        except Exception:  # noqa: BLE001
            return
        rect = snap.get("screen_rect")
        frames = int(snap.get("frames") or 0)
        # 应用自己算的「这一帧画出来长什么样」。必须拿它当前提:半身态只露
        # 头肩,用户不动鼠标时连续帧的可见像素**本来就可能完全相同**(眨眼
        # 之间没有任何变化),那时屏幕不变是正确的,不是故障。
        # 只有「应用画的确实变了、屏幕却没变」才算表面陈旧。
        drawn_sig = str(snap.get("image_signature") or "")
        if not rect or not snap.get("visible") or snap.get("dragging"):
            self._last_shot = None
            self._stale_rounds = 0
            return

        shot = self._grab(rect)
        if shot is None:
            return
        drawn = frames - self._last_shot_frames if self._last_shot_frames >= 0 else 0
        previous = self._last_shot
        if previous is None:
            self._last_shot = shot
            self._last_shot_frames = frames
            self._last_shot_sig = drawn_sig
            return

        if shot != previous:
            # 屏幕变了 —— 一切正常,把基准往前推
            if self._stale_rounds:
                _log.info("画面已恢复更新(此前陈旧 %d 轮)", self._stale_rounds)
            self._stale_rounds = 0
            self._last_shot = shot
            self._last_shot_frames = frames
            self._last_shot_sig = drawn_sig
            return

        # 屏幕没变。画面签名只当**加速证据**,不当硬门槛:
        # 它约 3 次/秒才更新一次,拿它做硬门槛时会因采样锯齿把真卡住整个漏掉
        # (实测:用户报「卡住了」而日志一条都没有)。所以拿不到佐证时只是
        # 等更久,而不是永远不报。
        if drawn < STALE_MIN_FRAMES:
            return

        self._stale_rounds += 1
        proven = bool(drawn_sig) and drawn_sig != self._last_shot_sig
        needed = STALE_SAMPLES if proven else STALE_SAMPLES_NO_PROOF
        if self._stale_rounds < needed:
            return
        rounds = self._stale_rounds
        self._stale_rounds = 0
        self._repairs += 1
        _log.warning(
            "画面陈旧:期间画了 %d 帧、屏幕像素纹丝不动 %d 轮(%s)"
            " —— 强制重新提交(第 %d 次)。快照=%s",
            drawn,
            rounds,
            "画面内容确实变过" if proven else "无签名佐证,按长窗口判定",
            self._repairs,
            {
                k: snap.get(k)
                for k in (
                    "widget_size",
                    "window_size",
                    "dpr",
                    "screen_rect",
                    "screen_rect_source",
                    "ticks",
                )
            },
        )
        self.surface_stale.emit()

    @staticmethod
    def _grab(rect):
        """抓一块屏幕并返回其哈希;抓不到返回 None(绝不能因此拖垮看门狗)。"""
        try:
            import mss

            box = {
                "left": int(rect[0]), "top": int(rect[1]),
                "width": max(1, int(rect[2] - rect[0])),
                "height": max(1, int(rect[3] - rect[1])),
            }
            with mss.mss() as sct:
                return hashlib.blake2b(
                    bytes(sct.grab(box).rgb), digest_size=8
                ).digest()
        except Exception:  # noqa: BLE001 — 缺 mss / 抓屏失败都只是少一项诊断
            return None

    def _check_gui(self) -> None:
        idle = time.monotonic() - self._last_beat
        if idle < self._stall_seconds:
            return
        if self._reported:
            return  # 同一次卡死只报一次,恢复后才会再报
        self._reported = True
        _log.error(
            "GUI 线程已 %.1f 秒无响应,桌宠窗口(置顶)会连同它盖住的屏幕一起卡住。"
            "主线程调用栈:\n%s",
            idle,
            self._main_stack(),
        )

    def _check_sprite(self) -> None:
        """立绘明明可见却不再出帧时报警,并说清是哪一环停了。"""
        if self._sprite_liveness is None:
            return
        try:
            snap = self._sprite_liveness() or {}
        except Exception:  # noqa: BLE001
            return
        if not snap or not snap.get("visible"):
            self._sprite_reported = False
            self._last_frames = -1
            self._last_pose_signature = ""
            self._last_image_signature = ""
            self._pose_since = 0.0
            self._image_since = 0.0
            self._signature_reported = False
            return

        now = time.monotonic()
        tick_age = now - float(snap.get("at") or 0.0)
        frames = int(snap.get("frames") or 0)
        if frames != self._last_frames:
            self._last_frames = frames
            self._frames_since = now
            if self._sprite_reported:
                self._sprite_reported = False
                _log.info("立绘渲染已恢复")

        # Compare pose and visible-image signatures independently. A model can
        # keep updating hidden body/physics parameters while the cropped chat
        # region remains pixel-identical; that must still be reported.
        pose = str(snap.get("pose_signature") or "")
        image = str(snap.get("image_signature") or "")
        if pose:
            if pose != self._last_pose_signature:
                self._last_pose_signature = pose
                self._pose_since = now
            elif self._pose_since <= 0:
                self._pose_since = now
        if image:
            if image != self._last_image_signature:
                self._last_image_signature = image
                self._image_since = now
                if self._signature_reported:
                    self._signature_reported = False
                    _log.info("立绘可见图像已恢复变化")
            elif self._image_since <= 0:
                self._image_since = now
            elif now - self._image_since >= self._stall_seconds and not self._signature_reported:
                self._signature_reported = True
                pose_stuck = self._pose_since > 0 and now - self._pose_since >= self._stall_seconds
                reason = "模型姿态和可见图像都不变" if pose_stuck else "模型参数仍在变化但可见聊天裁剪区域不变"
                _log.error(
                    "立绘帧仍在增加,但可见图像已 %.1f 秒不变（%s）。快照=%s",
                    now - self._image_since,
                    reason,
                    snap,
                )

        stuck_for = now - self._frames_since
        if stuck_for < self._stall_seconds or self._sprite_reported:
            return
        self._sprite_reported = True
        if tick_age >= self._stall_seconds:
            # tick 都不跑了 → 定时器被停掉 / 控件被判定隐藏
            _log.error(
                "立绘渲染循环已停摆 %.1f 秒(定时器不再触发,tick 停了 %.1f 秒)。"
                "快照=%s —— 画面会定格,但进程本身是活的。",
                stuck_for,
                tick_age,
                snap,
            )
        else:
            # tick 在跑但画不出新帧 → paintEvent 没被调用或渲染失败
            _log.error(
                "立绘 %.1f 秒没有出新帧,但 tick 仍在跑(%.1f 秒前)。"
                "快照=%s —— 是 paintEvent 没被触发或渲染拿不到图。",
                stuck_for,
                tick_age,
                snap,
            )

    def _main_stack(self) -> str:
        try:
            frame = sys._current_frames().get(self._gui_thread_id)
        except Exception:  # noqa: BLE001
            return "(取主线程栈失败)"
        if frame is None:
            return "(主线程已不存在)"
        try:
            return "".join(traceback.format_stack(frame))
        except Exception:  # noqa: BLE001
            return "(格式化调用栈失败)"

    def stop(self) -> None:
        self._stop.set()
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._thread = None
