"""Live2D 主桌宠立绘控件（PetSprite 的 drop-in 替身）。

对外接口与 pet_sprite.PetSprite 完全一致——构造签名、set_animation、setFixedDisplaySize、
animation_name、以及自带的拖动/点击/右键处理——所以 window_pet 只需在构造处二选一，
其余调用点（约 10 处 set_animation / setFixedDisplaySize、eventFilter）一律不用改。

渲染走 Live2DRenderer（离屏 FBO→QImage），本控件是普通 QWidget，在半透明无边框窗里
靠 QPainter 合成，不会黑底。模型加载失败 / 渲染器不可用时句柄为 None，paintEvent 画透明，
不崩——真正的回退（换回 PetSprite）由 window_pet 在构造时决定。
"""
from __future__ import annotations

import hashlib
import math
import sys
from typing import Optional

import time

from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from .live2d_render import Live2DRenderer
from . import emotion as emotion_map
from .gesture import GestureEngine
from .log import get_logger

_log = get_logger("live2d_pet")

# 事件名 → Live2D motion 组名的默认映射。不同模型组名各异，命中不到就安全 no-op；
# 框架阶段先给 Cubism 样板模型常见的组名，真机可按所用模型再调。
_DEFAULT_MOTION_MAP: dict[str, str] = {
    "idle": "Idle",
    "thinking": "Idle",
    "cheerful": "TapBody",
    "waving": "TapBody",
    "serious": "Idle",
    "shy": "TapBody",
}

# 立绘默认宽高比（无模型 canvas 信息时用）：全身 Live2D 模型通常 2:1 竖向。
_DEFAULT_ASPECT = 2.0

# 底部裁剪上限。全身模型的头部大约只占顶上 20~25%,想切出「头+肩」的紧半身像
# 需要裁掉七成以上,卡在 0.6 会够不着。留 0.82 作硬上限:再高就只剩额头了。
MAX_BOTTOM_CROP = 0.82

# 兜底强制提交的间隔(秒)。透明分层窗口偶尔会留着旧表面,强刷能治;
# 但强刷是同步的,每帧都做会把 GUI 线程饿死(见 _tick 的说明),所以降到每秒一次。
_FORCED_COMMIT_SECONDS = 1.0


def _crop_visible_frame(image: QImage, width: int, height: int) -> QImage:
    """Return exactly the top region that the translucent widget displays.

    Drawing an image several times taller than a layered QWidget and relying
    on the compositor's clip can leave a stale surface after rapid resizes.
    A detached, widget-sized image also lets liveness hash what the user sees.
    """
    if image.isNull():
        return image
    width = max(1, int(width))
    height = max(1, int(height))
    copy_w = min(width, image.width())
    copy_h = min(height, image.height())
    visible = image.copy(0, 0, copy_w, copy_h)
    if visible.width() != width or visible.height() != height:
        visible = visible.scaled(
            width,
            height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return visible


def _image_signature(image: QImage) -> str:
    """Return a compact signature for the pixels actually submitted to Qt."""
    if image.isNull() or image.width() <= 0 or image.height() <= 0:
        return ""
    try:
        return hashlib.blake2b(image.bits(), digest_size=8).hexdigest()
    except Exception:  # noqa: BLE001
        return ""


def _load_model_refs(model_path: str) -> dict:
    """安全读取 model3.json 的 FileReferences,失败返回空 dict。"""
    try:
        import json
        from pathlib import Path

        data = json.loads(Path(model_path).read_text(encoding="utf-8"))
        refs = data.get("FileReferences", {})
        return refs if isinstance(refs, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _existing_expressions(model_path: str, candidates: list[str]) -> list[str]:
    """从 model3.json 里筛出模型真实存在的表情名（SetExpression 不存在的名字会顶掉当前表情）。"""
    names = {e.get("Name") for e in _load_model_refs(model_path).get("Expressions", [])}
    return [c for c in candidates if c in names]


def _existing_motion_groups(model_path: str) -> set[str]:
    """model3.json 里声明的动作组名集合。"""
    motions = _load_model_refs(model_path).get("Motions")
    return set(motions.keys()) if isinstance(motions, dict) else set()


def _load_part_names(model_path: str) -> dict[str, str]:
    """cdi3.json 的 部件ID→显示名(中文)。没有 cdi3 时空表,摸哪都是默认反应。"""
    try:
        import json
        from pathlib import Path

        mp = Path(model_path)
        data = json.loads(mp.read_text(encoding="utf-8"))
        cdi = data.get("FileReferences", {}).get("DisplayInfo")
        if not cdi:
            return {}
        d = json.loads((mp.parent / cdi).read_text(encoding="utf-8"))
        return {p["Id"]: p.get("Name", "") for p in d.get("Parts", [])}
    except Exception:  # noqa: BLE001
        return {}


# 点击部位 → 情绪反应。按顺序匹配部件显示名关键词,先命中先用。
# 只把头部(摸头/捏脸/耳朵/尾巴)当抚摸区;身体/裙子不拦——留给默认行为(开关聊天),
# 否则点哪儿都是摸,聊天就没有入口了。
_TOUCH_RULES: list[tuple[tuple[str, ...], str]] = [
    (("耳",), "调皮"),
    (("尾",), "惊讶"),
    (("脸", "五官", "眼", "嘴", "鼻"), "害羞"),
    (("头", "发", "帽"), "开心"),
]


class Live2DPet(QWidget):
    """渲染 Live2D 模型的主桌宠立绘；接口对齐 PetSprite。"""

    def __init__(
        self,
        model_path: str,
        size: int,
        on_drag_window,
        on_click=None,
        on_context_menu=None,
    ) -> None:
        super().__init__()
        self._renderer = Live2DRenderer.instance()
        # 常驻初始表情:不同模型的隐藏水印开关命名不同,按模型实际有的表情过滤
        self._handle = self._renderer.load_model(
            model_path,
            init_expressions=_existing_expressions(model_path, ["关闭水印", "水印开关"]),
        )
        self._on_drag_window = on_drag_window
        self._on_click = on_click
        self._on_context_menu = on_context_menu
        self._dragging = False
        self._moved = False
        self._press_pos: Optional[QPoint] = None
        # 「按下了但没收到松开」连续多少帧了(自愈看门狗用,见 _heal_stuck_drag)
        self._no_button_ticks = 0
        # 双击序列里紧跟其后的那次松开要跳过,别再算一次单击
        self._suppress_next_click = False
        # 连续多少帧渲染返回空(画面定格)。0 = 正常
        self._render_fail_streak = 0
        # 成功绘制的帧数,以及 GUI 线程发布的健康快照(看门狗跨线程读它)。
        # 「渲染返回空=0」有两种可能:渲染一切正常,或者**渲染循环压根没跑**。
        # 日志里这两者长得一模一样,所以必须把 tick 的活跃度单独记出来。
        self._frames = 0
        self._ticks = 0
        self._last_paint_at = 0.0
        # 上次「强制提交」的时刻,把同步强刷限制在每秒一次
        self._last_forced_commit = 0.0
        self._liveness: dict = {}
        self._display_probe: dict = {}
        self._animation_name = ""
        # 只保留模型真实存在的动作组,其余映射剔除(避免每帧 MotionGroup not found 刷屏)
        groups = _existing_motion_groups(model_path)
        self._motion_map = {
            k: v for k, v in _DEFAULT_MOTION_MAP.items() if v in groups
        }
        # 模型有 Idle 但没有 TapBody 之类时,把落空的事件退回 Idle,至少有动作可播
        if "Idle" in groups:
            for k in _DEFAULT_MOTION_MAP:
                self._motion_map.setdefault(k, "Idle")

        # 宽高比：优先用模型 canvas，否则默认竖向。
        self._aspect = _DEFAULT_ASPECT
        if self._handle and self._handle.canvas_w > 0 and self._handle.canvas_h > 0:
            self._aspect = self._handle.canvas_h / self._handle.canvas_w

        # 底部裁剪比例(0~MAX_BOTTOM_CROP):裁掉画布底部——小到去固定水印(0.08),
        # 大到只留头肩的紧半身像。配 app-config.json 的 companionBottomCrop,默认 0 不裁。
        # 聊天时可由 window_pet 调 set_bottom_crop 临时切成半身像。
        try:
            from .config import load_app_config

            crop = float(load_app_config().get("companionBottomCrop", 0) or 0)
        except Exception:  # noqa: BLE001
            crop = 0.0
        # 未裁剪的原始宽高比:切换裁剪时要拿它重算,不能在已裁过的值上再乘
        self._base_aspect = self._aspect
        self._bottom_crop = min(max(crop, 0.0), MAX_BOTTOM_CROP)
        self._aspect = self._base_aspect * (1.0 - self._bottom_crop)

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30fps，与 PetSprite 同量级
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        # 情绪表情:说话时切,过一阵自动回默认脸(表情不该永远挂在脸上)
        self._emotion_revert = QTimer(self)
        self._emotion_revert.setSingleShot(True)
        self._emotion_revert.setInterval(10_000)
        self._emotion_revert.timeout.connect(self._clear_emotion)

        # 参数手势:情绪触发大动作,空闲随机微动作(面捕模型没有 motion 文件也能动)
        self._gestures = GestureEngine()
        # 摸头摸尾巴:点击命中部件 → 部位反应(表情+手势)
        self._part_names = _load_part_names(model_path)

        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)  # 未按键也收 move 事件 → 眼神跟随
        self.setFixedDisplaySize(size)
        # 初始动画名不能直接设成 idle 后就短路；显式启动一次动作组，
        # 让首次显示与后续切换都拥有可恢复的 motion_group。
        self.set_animation("idle")

    @property
    def loaded(self) -> bool:
        """模型是否真的加载成功（window_pet 可据此决定是否回退）。"""
        return self._handle is not None

    # —— 与 PetSprite 同名接口 ——

    def setFixedDisplaySize(self, size: int) -> None:  # noqa: N802 兼容 PetSprite
        size = max(1, int(size))
        height = max(1, round(size * self._aspect))
        if (
            getattr(self, "_size", None) == size
            and self.width() == size
            and self.height() == height
        ):
            self._ensure_animation_timer()
            return
        self._size = size
        self.setFixedSize(size, height)

    def set_bottom_crop(self, crop: float) -> None:
        """切换底部裁剪:聊天时切半身像、收起时回全身。

        只改画多少,不改模型渲染尺寸——头部大小和位置不动,变的是下面留多少。
        PetSprite(Doro 立绘)没有这个接口,调用方用 getattr 探测后再调。
        """
        value = min(max(float(crop), 0.0), MAX_BOTTOM_CROP)
        if abs(value - self._bottom_crop) < 1e-6:
            return
        self._bottom_crop = value
        self._aspect = self._base_aspect * (1.0 - value)
        self.setFixedDisplaySize(self._size)
        self.update()

    def set_display_state(self, size: int, crop: float) -> None:
        """Apply display size and crop together during a shape transition.

        The old caller changed crop first (which resized the widget) and then
        changed the display size again. That created two native resize/FBO
        transitions in one layout pass. Keeping the pair atomic avoids a
        transient geometry and gives the animation loop one stable frame size.
        """
        value = min(max(float(crop), 0.0), MAX_BOTTOM_CROP)
        size = max(1, int(size))
        crop_changed = abs(value - self._bottom_crop) >= 1e-6
        self._bottom_crop = value
        self._aspect = self._base_aspect * (1.0 - value)
        self._size = size
        height = max(1, round(size * self._aspect))
        state_key = (size, height, round(value, 6))
        state_changed = getattr(self, "_last_display_state", None) != state_key
        self._last_display_state = state_key
        if crop_changed or self.width() != size or self.height() != height:
            self.setFixedSize(size, height)
            self.update()
        self._ensure_animation_timer()
        if state_changed:
            timer = getattr(self, "_timer", None)
            try:
                visible = bool(self.isVisible())
            except Exception:
                visible = False
            _log.info(
                "Live2D 显示状态：size=%dx%d crop=%.3f timer=%s visible=%s",
                size,
                height,
                value,
                bool(timer is not None and timer.isActive()),
                visible,
            )
            self._begin_display_probe()
            # Windows 的透明顶层窗口在父子控件同一轮改变尺寸后，偶尔会继续
            # 显示旧的 layered surface。等布局和 DPI 几何都落定后各强刷一次。
            QTimer.singleShot(0, self._refresh_composited_surface)
            QTimer.singleShot(80, self._refresh_composited_surface)

    def set_animation(self, animation: str) -> None:
        if animation == self._animation_name:
            return
        self._animation_name = animation
        group = self._motion_map.get(animation)
        if group:
            self._renderer.start_random_motion(self._handle, group)

    @property
    def animation_name(self) -> str:
        return self._animation_name

    # —— 情绪表情(LLM 结构化输出驱动) ——

    def set_emotion(self, emotion: str) -> None:
        """按情绪词切表情;"平静"/未知词清表情。10 秒后自动回默认脸。"""
        if self._handle is None:
            return
        expr = emotion_map.expression_for(emotion)
        _log.info(f"情绪→表情: {emotion} → {expr}")
        self._renderer.set_emotion_expression(self._handle, expr)
        self._gestures.play_emotion(emotion)
        if expr:
            self._emotion_revert.start()
        else:
            self._emotion_revert.stop()

    def _clear_emotion(self) -> None:
        if self._handle is not None:
            self._renderer.set_emotion_expression(self._handle, None)

    # —— 语音口型(VoicePlayer.mouth_level 驱动) ——

    def set_mouth_level(self, level: float) -> None:
        """0~1 张嘴幅度;说完话传 0 后释放控制权(动作/表情继续管嘴)。"""
        if self._handle is None:
            return
        self._handle.mouth_open = max(0.0, min(1.0, level)) if level > 0.0 else None

    # —— 绘制 ——

    def _heal_stuck_drag(self) -> None:
        """按下之后没收到松开时自愈。

        右键菜单的嵌套事件循环、点击瞬间整窗 setFixedSize、鼠标抓取被别人抢走,
        都可能让 mouseReleaseEvent 丢掉。只要丢一次,_dragging 就永远是 True,
        而 _tick 里 `not self._dragging` 才做视线跟随 —— 表现就是「点一下之后
        桌宠不动了」,而且怎么等都不会自己好。这也解释了为什么是「有时」。

        判据是系统真实的按键状态,不是我们自己记的标志。连续几帧都没按键才动手,
        避开「刚按下、按键状态还没同步」的竞态。
        """
        if not self._dragging:
            self._no_button_ticks = 0
            return
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self._no_button_ticks = 0
            return
        self._no_button_ticks += 1
        if self._no_button_ticks < 3:  # ~100ms,躲开按下瞬间的竞态
            return
        self._no_button_ticks = 0
        self._dragging = False
        self._moved = False
        self._press_pos = None
        try:
            self.releaseMouse()
        except Exception:  # noqa: BLE001
            pass
        _log.info("补收丢失的鼠标松开事件,恢复视线跟随")
        if self._on_drag_window is not None:
            try:
                self._on_drag_window(QCursor.pos(), None)
            except Exception:  # noqa: BLE001 — 自愈失败也不能让渲染停掉
                pass

    def _tick(self) -> None:
        """每帧:全局眼神跟随(鼠标在屏幕任何位置都看向它)+ 重绘。"""
        self._heal_stuck_drag()
        self._ticks += 1
        if self._handle is not None and not self._dragging:
            cursor = QCursor.pos()
            center = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 3))
            # 以"头部"(窗口上 1/3 处)为原点;半个屏幕的距离≈看满偏角,超出截断
            screen = self.screen() or self.window().screen()
            geo = screen.geometry() if screen else None
            span_x = (geo.width() if geo else 1920) / 2.0
            span_y = (geo.height() if geo else 1080) / 2.0
            nx = max(-1.0, min(1.0, (cursor.x() - center.x()) / span_x))
            ny = max(-1.0, min(1.0, -(cursor.y() - center.y()) / span_y))
            self._renderer.drag(self._handle, nx, ny)
        # 每帧把**整个顶层窗口**标脏,而不是只标立绘自己。
        #
        # 现场证据(健康检查):聊天态 5 秒内 frames=+113、poseChanged=True、
        # visibleImageChanged=True —— 帧确实画出来了、像素确实在变,但屏幕
        # 不更新;而且**用户打的字同样不显示**。输入框和立绘是完全不同的两个
        # 子控件,两个都不刷新,说明陈旧的是整个透明窗口的表面,不是某个控件。
        #
        # 桌宠窗是 Frameless + Tool + WA_TranslucentBackground,在 Windows 上
        # 走分层窗口(WS_EX_LAYERED)。只标子控件脏时 Qt 只提交那一小块局部区域,
        # 而分层窗口的局部提交在分数缩放(实测 dpr=1.25)下并不可靠——只有整窗
        # 尺寸变化才必然重新提交,这正好解释了「切回全身再切回来字就出现了」。
        #
        # 标脏整窗 = 每次都提交完整表面,正是 UpdateLayeredWindow 需要的形态。
        # 代价可控:贵的是 Live2D 的 GL 渲染那一份(每帧本来就要做),多出来的
        # 只是气泡和输入框的光栅重绘。
        top = self.window()
        (top if top is not None else self).update()
        now = time.monotonic()
        if now - self._last_forced_commit >= _FORCED_COMMIT_SECONDS:
            # 兜底:每秒一次同步整窗强刷。同步强刷不能每帧做——它会把 GUI
            # 线程的时间全占掉,输入事件被饿死(上一版就是这么卡的)。
            self._last_forced_commit = now
            self._refresh_composited_surface()
        self._publish_liveness()
        self._maybe_log_display_health()

    def _publish_liveness(self) -> None:
        """发布不含原生对象的渲染快照，供独立看门狗线程读取。"""
        handle = self._handle
        top = self.window()
        # 立绘在屏幕上的物理矩形:看门狗据此截屏,判断「画出来的帧到底有没有
        # 提交到屏幕」。必须在 GUI 线程算好(mapToGlobal 是 Qt 调用),
        # 看门狗线程只读这份纯数字快照。
        screen_rect = None
        screen_rect_source = "none"
        try:
            if self.isVisible():
                screen_rect, screen_rect_source = self._physical_screen_rect()
        except Exception:  # noqa: BLE001
            screen_rect = None
        self._liveness = {
            "at": time.monotonic(),
            "ticks": self._ticks,
            "frames": self._frames,
            "last_paint_at": self._last_paint_at,
            "visible": self.isVisible(),
            "dragging": self._dragging,
            "fail_streak": self._render_fail_streak,
            "has_handle": handle is not None,
            "screen_rect": screen_rect,
            "screen_rect_source": screen_rect_source,
            "model_updates": int(getattr(handle, "update_count", 0)) if handle is not None else 0,
            "pose_signature": str(getattr(handle, "pose_signature", "")) if handle is not None else "",
            "image_signature": (
                str(getattr(handle, "visible_image_signature", ""))
                or str(getattr(handle, "image_signature", ""))
                if handle is not None
                else ""
            ),
            "motion_group": getattr(handle, "motion_group", None) if handle is not None else None,
            "motion_started": bool(getattr(handle, "motion_started", False)) if handle is not None else False,
            "motion_restarts": int(getattr(handle, "motion_restart_count", 0)) if handle is not None else 0,
            "widget_size": (self.width(), self.height()),
            "window_size": (top.width(), top.height()),
            "dpr": round(float(self.devicePixelRatioF()), 3),
        }

    def _physical_screen_rect(self):
        """Map the sprite widget to mss physical-pixel coordinates."""
        dpr = float(self.devicePixelRatioF())
        top = self.window()
        if sys.platform == "win32" and top is not None:
            try:
                import ctypes

                class _RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]

                rect = _RECT()
                if ctypes.windll.user32.GetWindowRect(
                    int(top.winId()), ctypes.byref(rect)
                ):
                    offset = self.mapTo(top, QPoint(0, 0))
                    left = int(round(rect.left + offset.x() * dpr))
                    top_px = int(round(rect.top + offset.y() * dpr))
                    return (
                        left,
                        top_px,
                        left + int(round(self.width() * dpr)),
                        top_px + int(round(self.height() * dpr)),
                    ), "win32"
            except Exception:  # noqa: BLE001
                pass

        tl = self.mapToGlobal(QPoint(0, 0))
        return (
            int(round(tl.x() * dpr)),
            int(round(tl.y() * dpr)),
            int(round((tl.x() + self.width()) * dpr)),
            int(round((tl.y() + self.height()) * dpr)),
        ), "qt-dpr-fallback"

    def _begin_display_probe(self) -> None:
        """记录形态切换起点，5/10 秒后输出一次可核对的健康快照。"""
        if getattr(self, "_timer", None) is None:
            return
        handle = self._handle
        self._display_probe = {
            "at": time.monotonic(),
            "ticks": self._ticks,
            "frames": self._frames,
            "updates": int(getattr(handle, "update_count", 0)) if handle is not None else 0,
            "pose": str(getattr(handle, "pose_signature", "")) if handle is not None else "",
            "image": (
                str(getattr(handle, "visible_image_signature", ""))
                or str(getattr(handle, "image_signature", ""))
                if handle is not None
                else ""
            ),
            "restarts": int(getattr(handle, "motion_restart_count", 0)) if handle is not None else 0,
            "logged": set(),
        }

    def _maybe_log_display_health(self) -> None:
        probe = getattr(self, "_display_probe", None)
        if not probe:
            return
        elapsed = time.monotonic() - float(probe["at"])
        for seconds in (5, 10):
            if elapsed < seconds or seconds in probe["logged"]:
                continue
            probe["logged"].add(seconds)
            handle = self._handle
            pose = str(getattr(handle, "pose_signature", "")) if handle is not None else ""
            image = (
                str(getattr(handle, "visible_image_signature", ""))
                or str(getattr(handle, "image_signature", ""))
                if handle is not None
                else ""
            )
            live = self._liveness
            top = self.window()
            _log.info(
                "Live2D 健康检查(%d秒):ticks=+%d frames=+%d updates=+%d "
                "poseChanged=%s visibleImageChanged=%s motionRestarts=+%d "
                "timer=%s visible=%s widget=%dx%d window=%dx%d dpr=%.2f "
                "screenRect=%s rectSource=%s",
                seconds,
                self._ticks - int(probe["ticks"]),
                self._frames - int(probe["frames"]),
                int(getattr(handle, "update_count", 0)) - int(probe["updates"]) if handle is not None else 0,
                bool(pose and pose != probe["pose"]),
                bool(image and image != probe["image"]),
                int(getattr(handle, "motion_restart_count", 0)) - int(probe["restarts"]) if handle is not None else 0,
                self._timer.isActive(),
                self.isVisible(),
                self.width(),
                self.height(),
                top.width(),
                top.height(),
                self.devicePixelRatioF(),
                live.get("screen_rect"),
                live.get("screen_rect_source"),
            )

    def _refresh_composited_surface(self) -> None:
        """强制把子控件像素和透明顶层窗口的 backing store 一起提交。"""
        if not self.isVisible():
            return
        self._ensure_animation_timer()
        self.repaint()
        top = self.window()
        if top is not self:
            top.repaint()

    def _ensure_animation_timer(self) -> None:
        """Recover the frame timer after a transient Qt layout hide/resize."""
        timer = getattr(self, "_timer", None)
        if timer is not None and self.isVisible() and not timer.isActive():
            timer.start()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._handle is None:
            return  # 透明：实际不会走到（window_pet 会回退 PetSprite），仅防御
        offsets = self._gestures.sample()
        if not offsets and self._handle is not None:
            # This model's Idle motion mostly drives tear/physics parameters;
            # add a tiny head sway so the cropped chat portrait still visibly
            # lives. Renderer applies it after gaze, so cursor tracking wins.
            now = time.monotonic()
            offsets = {
                "ParamAngleZ": 2.2 * math.sin(now * (2.0 * math.pi / 6.0)),
                "ParamAngleY": 1.2 * math.sin(now * (2.0 * math.pi / 8.0) + 0.8),
                "ParamAngleX": 1.0 * math.sin(now * (2.0 * math.pi / 9.0) + 1.6),
            }
        self._handle.param_offsets = offsets
        dpr = self.devicePixelRatioF()
        pw = max(1, int(round(self.width() * dpr)))
        ph = max(1, int(round(self.height() * dpr)))
        # 底部裁剪:按未裁剪的完整高度渲染,只画上面部分(水印区留在画外)
        full_ph = max(1, int(round(ph / (1.0 - self._bottom_crop)))) if self._bottom_crop else ph
        image = self._renderer.render(self._handle, pw, full_ph)
        if image is None or image.isNull():
            # 渲染失败时 paintEvent 不绘制 → 画面定格在上一帧,看着就是"卡住不动"。
            # 渲染器里 makeCurrent 失败是静默返回的,不留一行日志,所以这里必须
            # 自己记账,否则用户报"卡住了"时日志一片干净、无从下手。
            self._render_fail_streak += 1
            if self._render_fail_streak in (1, 30, 300, 3000):
                _log.warning(
                    "Live2D 渲染返回空,画面已定格 %d 帧(约 %.1f 秒)",
                    self._render_fail_streak,
                    self._render_fail_streak * 0.033,
                )
            return
        if self._render_fail_streak:
            _log.info("Live2D 渲染恢复(定格了 %d 帧)", self._render_fail_streak)
            self._render_fail_streak = 0
        # Convert the oversized full-model frame into the exact pixels the
        # compact widget displays. Do not leave clipping to the Windows
        # layered-window compositor after repeated full/chat shape switches.
        image = _crop_visible_frame(image, pw, ph)
        image.setDevicePixelRatio(dpr)
        # Hash the cropped widget-sized image, not the full model canvas.
        if (self._frames + 1) % 5 == 0:
            self._handle.visible_image_signature = _image_signature(image)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 整帧替换(含 alpha),不与上一帧合成——否则半透明窗复用表面时旧帧透出,
        # 看起来就是"画了一次再也不更新"(眼神/表情像被冻住)。
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(0, 0, image)
        painter.end()
        self._frames += 1
        self._last_paint_at = time.monotonic()

    # —— 可见性：隐藏时停渲染，省 GL（反作弊隐藏桌宠期间不空跑）——

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._ensure_animation_timer()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # setFixedSize() can be delivered while a child is briefly hidden by
        # a parent layout. Restart on the resize edge as well as showEvent.
        self._ensure_animation_timer()

    # —— 鼠标处理（照搬 PetSprite，保证 window_pet 拖动/eventFilter 行为不变）——

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._moved = False
            self._press_pos = event.globalPosition().toPoint()
            self._on_drag_window(event.globalPosition().toPoint(), True)
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            pos = event.globalPosition().toPoint()
            if not self._moved and self._press_pos is not None:
                delta = pos - self._press_pos
                if abs(delta.x()) > 4 or abs(delta.y()) > 4:
                    self._moved = True
            # 超过阈值才真的拖窗口:轻点(手抖 1~2px)算点击→摸头反应,不挪窗
            if self._moved:
                self._on_drag_window(pos, False)
            event.accept()
            return
        # 眼神跟随由 _tick 全局驱动(鼠标不在窗口上也跟),这里无需处理

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        # 只认左键:右键松开(菜单)不该被当成"点击立绘",更不该顺手清掉拖动状态
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        was_click = self._dragging and not self._moved
        self._dragging = False
        self._no_button_ticks = 0
        self._press_pos = None
        try:
            self.releaseMouse()
        except Exception:  # noqa: BLE001
            pass
        self._on_drag_window(event.globalPosition().toPoint(), None)
        if self._suppress_next_click:
            # 双击序列的第二次松开:双击已经处理过了,别再当成一次单击
            self._suppress_next_click = False
        elif was_click:
            pos = event.position()
            self._touch_react(pos.x(), pos.y())  # 单击 = 摸头,不开关聊天
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        """双击开关聊天。

        单击留给摸头:两个手势分开之后,抚摸区盖满整个立绘也不会挡住聊天入口。
        另外 Qt 的双击序列是 按下→松开→双击→松开,而 QWidget 默认把「双击」
        当成又一次按下 —— 于是靠单击开关聊天时,双击会「开一次又关一次」,
        表现为完全没反应。不接管这个事件就修不掉。
        """
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        self._suppress_next_click = True
        self._dragging = False
        self._no_button_ticks = 0
        self._press_pos = None
        try:
            self.releaseMouse()
        except Exception:  # noqa: BLE001
            pass
        self._on_drag_window(event.globalPosition().toPoint(), None)
        if self._on_click is not None:
            self._on_click()
        event.accept()

    def _touch_react(self, x: float, y: float) -> bool:
        """播抚摸反应(摸头/捏脸/揪耳朵),返回是否命中了抚摸区。

        只在**单击**时调用。开关聊天走双击,两个手势物理分开,所以这里
        无论命不命中都不会挡住聊天入口。

        历史教训:早先是"命中头部就吃掉点击",靠"身体/裙子不在抚摸规则里"
        给单击开关聊天留入口。等立绘被裁成半身像(companionChatBottomCrop=0.7)
        之后身体和裙子全没了,可见区域只剩前发/后发/脸/五官,于是每一次点击
        都被吃掉,聊天窗再也开不了也关不掉——而那个关不掉的置顶透明窗还会
        吃光它盖住那片屏幕的点击。手势分开之后这类冲突不可能再发生。
        """
        if self._handle is None:
            return False
        # 必须走渲染器代理:它会先切到 GL 上下文再调原生命中测试。
        # 直接碰 self._handle.model 就是在上下文之外调 Cubism —— 未定义行为。
        dpr = self.devicePixelRatioF()
        hits = self._renderer.hit_part(self._handle, x * dpr, y * dpr)
        if not hits:
            return False
        # 逐个部件按命中顺序匹配(靠前的是视觉上层,如前发在脸之上)
        for pid in hits:
            name = self._part_names.get(pid, "")
            for keywords, emotion in _TOUCH_RULES:
                if any(k in name for k in keywords):
                    _log.info(f"摸到 {name}({pid}) → {emotion}")
                    self.set_emotion(emotion)
                    return True
        return False

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if self._on_context_menu is not None:
            self._on_context_menu(event.globalPos())
            event.accept()
