"""Live2D 主桌宠立绘控件（PetPlaceholder 的 drop-in 替身）。

对外接口与 pet_placeholder.PetPlaceholder 完全一致——构造签名、set_animation、setFixedDisplaySize、
animation_name、以及自带的拖动/点击/右键处理——所以 pet_window 只需在构造处二选一，
其余调用点（约 10 处 set_animation / setFixedDisplaySize、eventFilter）一律不用改。

渲染走 Live2DRenderer（离屏 FBO→QImage），本控件是普通 QWidget，在半透明无边框窗里
靠 QPainter 合成，不会黑底。模型加载失败 / 渲染器不可用时句柄为 None，paintEvent 画透明，
不崩——真正的回退（换回 PetPlaceholder）由 pet_window 在构造时决定。
"""
from __future__ import annotations

import math
from typing import Optional

import time

from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from personai.desktop.live2d_render import Live2DRenderer
from .drag_gesture import abort_drag_event, end_drag, left_button_down, poll_drag_release
from personai.desktop import emotion as emotion_map
from personai.desktop.gesture import GestureEngine
from personai.common.log import get_logger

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

# 帧率档位:(空闲帧间隔ms, 活动帧间隔ms)。原先固定 66/33(15/30fps),
# 实测整帧(模型 Update+Draw+回读)中位只要 ~2ms,一半的帧预算都浪费在等定时器上,
# 所以默认提到 30/60fps。弱机(软件 GL)靠 _adapt_interval 自动降档,不会硬卡。
FRAME_PRESETS: dict[str, tuple[int, int]] = {
    'saver': (66, 33),      # 15 / 30 fps:笔记本电池、远程桌面
    'standard': (33, 33),   # 30 / 30 fps
    'smooth': (33, 16),     # 30 / 60 fps:默认(静置省一点,动作/说话/拖动满 60)
    'ultra': (16, 16),      # 60 / 60 fps:全程满帧,吃 CPU 换顺滑
}
# 由快到慢。自适应降档按这个顺序退,不能退到比当前档更快的档。
FRAME_PRESET_ORDER = ('ultra', 'smooth', 'standard', 'saver')
DEFAULT_FRAME_PRESET = 'smooth'
# 默认档位=档位表里的 smooth。保留这两个名字是因为测试与外部代码按它们断言。
IDLE_FRAME_MS = FRAME_PRESETS[DEFAULT_FRAME_PRESET][0]
ACTIVE_FRAME_MS = FRAME_PRESETS[DEFAULT_FRAME_PRESET][1]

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
    if image.width() == width and image.height() == height:
        return image  # render() already owns these pixels; no second full-frame copy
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
    """渲染 Live2D 模型的主桌宠立绘；接口对齐 PetPlaceholder。"""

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
        self._cached_frame: Optional[QImage] = None
        self._cached_frame_key = None
        self._frame_pending = True
        self._active_until = 0.0
        self._last_cursor = None
        self._liveness: dict = {}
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
        # 聊天时可由 pet_window 调 set_bottom_crop 临时切成半身像。
        try:
            from personai.config import load_app_config

            crop = float(load_app_config().get("companionBottomCrop", 0) or 0)
        except Exception:  # noqa: BLE001
            crop = 0.0
        # 未裁剪的原始宽高比:切换裁剪时要拿它重算,不能在已裁过的值上再乘
        self._base_aspect = self._aspect
        self._bottom_crop = min(max(crop, 0.0), MAX_BOTTOM_CROP)
        self._aspect = self._base_aspect * (1.0 - self._bottom_crop)

        # 帧率档位:读 app-config 的 companionFps(saver/standard/smooth),
        # 改完重启桌宠生效。自适应降档:渲染耗时逼近帧预算时自动退一档,
        # 避免弱机(软件 GL / 远程桌面)上 60fps 变成卡顿+满载。
        self._idle_interval, self._active_interval = self._resolve_frame_preset()
        self._frame_preset = self._preset_name()
        self._preset_floor = 0            # 自适应已降了几档(只能降到最保守档)
        self._render_ms = 0.0             # 渲染耗时的指数滑动均值(降档依据)
        self._slow_ticks = 0
        self._fast_ticks = 0
        # 首帧要编译 shader/建 FBO/上传模型,单帧能到几百 ms。开头这段不参与
        # 升降档判断,否则每次开聊天(重建渲染尺寸)都会把帧率误降到最低档。
        self._adapt_skip = 45

        self._timer = QTimer(self)
        # PreciseTimer:默认 CoarseTimer 会为了省电把间隔浮动 5%,帧间隔不稳
        # 比帧率低更「顿」——每帧时间抖一下,动作看着就是一顿一顿的。
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self._idle_interval)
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
        """模型是否真的加载成功（pet_window 可据此决定是否回退）。"""
        return self._handle is not None

    # —— 与 PetPlaceholder 同名接口 ——

    def setFixedDisplaySize(self, size: int) -> None:  # noqa: N802 兼容 PetPlaceholder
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
        # 尺寸变了 = FBO/渲染目标要重建,下一帧必然慢,别让它污染降档判断
        self._restart_warmup()

    def set_bottom_crop(self, crop: float) -> None:
        """切换底部裁剪:聊天时切半身像、收起时回全身。

        只改画多少,不改模型渲染尺寸——头部大小和位置不动,变的是下面留多少。
        PetPlaceholder(静态占位外观)没有这个接口,调用方用 getattr 探测后再调。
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
            self._restart_warmup()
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

    def set_clipped_display_state(
        self,
        render_size: int,
        crop: float,
    ) -> tuple[int, int]:
        """Keep one full-body render canvas and return the visible viewport.

        The parent clips this widget for the chat portrait. The Live2D widget
        itself therefore keeps one geometry and one FBO size while chat opens
        and closes.
        """
        size = max(1, int(render_size))
        value = min(max(float(crop), 0.0), MAX_BOTTOM_CROP)
        full_height = max(1, round(size * self._base_aspect))
        visible_height = max(1, round(full_height * (1.0 - value)))

        self._bottom_crop = 0.0
        self._aspect = self._base_aspect
        self._size = size
        if self.width() != size or self.height() != full_height:
            self.setFixedSize(size, full_height)
            self.update()
        self._ensure_animation_timer()
        return size, visible_height

    def set_animation(self, animation: str) -> None:
        if animation == self._animation_name:
            return
        self._animation_name = animation
        if animation != 'idle':
            self._activate_animation()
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
        self._activate_animation()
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
        if level > 0.0:
            self._activate_animation()

    def _preset_name(self) -> str:
        """app-config 的 companionFps,非法值/读不到时用默认档。"""
        try:
            from personai.config import load_app_config

            name = str(load_app_config().get('companionFps') or DEFAULT_FRAME_PRESET)
        except Exception:  # noqa: BLE001
            name = DEFAULT_FRAME_PRESET
        return name if name in FRAME_PRESETS else DEFAULT_FRAME_PRESET

    def _resolve_frame_preset(self) -> tuple[int, int]:
        return FRAME_PRESETS[self._preset_name()]

    def _adapt_interval(self, base: int, active: bool) -> int:
        """按实测渲染耗时把帧间隔退一档/升回去。

        退档条件:连续 45 帧渲染耗时均值超过帧预算的 65%(留下合成/上屏余量);
        升回条件:连续 120 帧不超过预算的 30%,避免在临界点上来回跳。
        降到底(最保守档)为止,不会再往下无限退。
        刚显示的一小段时间不参与判断:首帧要编译 shader / 建 FBO / 上传模型,
        单帧能到几百 ms,否则每次开聊天都会把帧率误降到最低档。
        """
        if self._adapt_skip > 0:
            self._adapt_skip -= 1
            self._slow_ticks = self._fast_ticks = 0
            return self._active_interval if active else self._idle_interval
        order = [FRAME_PRESETS[k] for k in FRAME_PRESET_ORDER]
        try:
            idx = order.index((self._idle_interval, self._active_interval))
        except ValueError:
            idx = 0
        if self._render_ms > base * 0.65:
            self._slow_ticks += 1
            self._fast_ticks = 0
            if self._slow_ticks >= 45 and idx < len(order) - 1:
                self._slow_ticks = 0
                self._preset_floor += 1
                self._idle_interval, self._active_interval = order[idx + 1]
                _log.warning(
                    "立绘渲染 %.1f ms 超出 %.0f ms 帧预算，帧率降一档：%d/%d fps",
                    self._render_ms, base, 1000 // max(1, self._idle_interval),
                    1000 // max(1, self._active_interval),
                )
        elif self._render_ms < base * 0.30 and self._preset_floor > 0:
            self._fast_ticks += 1
            self._slow_ticks = 0
            if self._fast_ticks >= 120:
                self._fast_ticks = 0
                self._preset_floor -= 1
                self._idle_interval, self._active_interval = order[idx - 1]
                _log.info(
                    "立绘渲染回到 %.1f ms，帧率升回：%d/%d fps",
                    self._render_ms, 1000 // max(1, self._idle_interval),
                    1000 // max(1, self._active_interval),
                )
        else:
            self._slow_ticks = 0
            self._fast_ticks = 0
        return self._active_interval if active else self._idle_interval

    def _activate_animation(self) -> None:
        self._active_until = time.monotonic() + 3.0
        if self._timer.interval() != self._active_interval:
            self._timer.setInterval(self._active_interval)

    # —— 绘制 ——

    def event(self, event):
        abort_drag_event(self, event)
        return super().event(event)

    def _heal_stuck_drag(self) -> None:
        poll_drag_release(self)

    def _tick(self) -> None:
        """每帧:全局眼神跟随(鼠标在屏幕任何位置都看向它)+ 重绘。"""
        self._heal_stuck_drag()
        self._ticks += 1
        if self._handle is not None and not self._dragging:
            cursor = QCursor.pos()
            if (cursor != self._last_cursor
                    and self.rect().adjusted(-30, -30, 30, 30).contains(self.mapFromGlobal(cursor))):
                self._activate_animation()
            self._last_cursor = cursor
            center = self.mapToGlobal(QPoint(self.width() // 2, self.height() // 3))
            # 以"头部"(窗口上 1/3 处)为原点;半个屏幕的距离≈看满偏角,超出截断
            screen = self.screen() or self.window().screen()
            geo = screen.geometry() if screen else None
            span_x = (geo.width() if geo else 1920) / 2.0
            span_y = (geo.height() if geo else 1080) / 2.0
            nx = max(-1.0, min(1.0, (cursor.x() - center.x()) / span_x))
            ny = max(-1.0, min(1.0, -(cursor.y() - center.y()) / span_y))
            self._renderer.drag(self._handle, nx, ny)
        active = (self._dragging or time.monotonic() < self._active_until
                  or self._animation_name not in ('', 'idle')
                  or (self._handle is not None and self._handle.mouth_open is not None))
        interval = self._adapt_interval(
            self._active_interval if active else self._idle_interval, active)
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        self._frame_pending = True
        self.update()
        self._publish_liveness()

    def _publish_liveness(self) -> None:
        """发布不含原生对象的渲染快照，供独立看门狗线程读取。"""
        handle = self._handle
        top = self.window()
        self._liveness = {
            "at": time.monotonic(),
            "ticks": self._ticks,
            "frames": self._frames,
            "last_paint_at": self._last_paint_at,
            "visible": self.isVisible(),
            "dragging": self._dragging,
            "fail_streak": self._render_fail_streak,
            "has_handle": handle is not None,
            "model_updates": int(getattr(handle, "update_count", 0)) if handle is not None else 0,
            "motion_group": getattr(handle, "motion_group", None) if handle is not None else None,
            "motion_started": bool(getattr(handle, "motion_started", False)) if handle is not None else False,
            "motion_restarts": int(getattr(handle, "motion_restart_count", 0)) if handle is not None else 0,
            "widget_size": (self.width(), self.height()),
            "window_size": (top.width(), top.height()),
            "dpr": round(float(self.devicePixelRatioF()), 3),
            "target_fps": round(1000 / self._timer.interval()),
            "render_ms": round(self._render_ms, 2),
            "frame_preset": self._preset_name(),
        }

    def _ensure_animation_timer(self) -> None:
        """Recover the frame timer after a transient Qt layout hide/resize."""
        timer = getattr(self, "_timer", None)
        if timer is not None and self.isVisible() and not timer.isActive():
            timer.start()

    def _render_frame(self) -> Optional[QImage]:
        if self._handle is None:
            return  # 透明：实际不会走到（pet_window 会回退 PetPlaceholder），仅防御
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
        # 只回读顶部 ph 行：裁切并进了渲染器那次拷贝，不再额外 copy + 缩放
        started = time.perf_counter()
        image = self._renderer.render(self._handle, pw, full_ph, visible_height=ph)
        # 实测耗时决定能不能守住当前帧率(见 _adapt_interval)。
        # EMA 取 0.2:大约 5 帧就跟上变化,又不被单帧毛刺带偏。
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self._render_ms = (self._render_ms * 0.8 + elapsed_ms * 0.2
                           if self._render_ms else elapsed_ms)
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
        # 常驻回读缓冲已是目标尺寸，这行是零拷贝 no-op；只有走了 toImage
        # 回退路径（无 numpy/PyOpenGL/驱动不支持）时才会真的裁剪。
        image = _crop_visible_frame(image, pw, ph)
        image.setDevicePixelRatio(dpr)
        self._frames += 1
        return image

    def paintEvent(self, event) -> None:  # noqa: N802
        # Qt can repaint repeatedly for expose/layout without an animation
        # tick. Reuse those pixels instead of another model update/GL readback.
        key = (self.width(), self.height(), self.devicePixelRatioF(), self._bottom_crop)
        if self._frame_pending or key != self._cached_frame_key:
            image = self._render_frame()
            self._frame_pending = False
            if image is not None and not image.isNull():
                self._cached_frame, self._cached_frame_key = image, key
        if self._cached_frame is None or key != self._cached_frame_key:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 整帧替换(含 alpha),不与上一帧合成——否则半透明窗复用表面时旧帧透出,
        # 看起来就是"画了一次再也不更新"(眼神/表情像被冻住)。
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(0, 0, self._cached_frame)
        painter.end()
        self._last_paint_at = time.monotonic()

    # —— 可见性：隐藏时停渲染，省 GL（免打扰隐藏桌宠期间不空跑）——

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._ensure_animation_timer()
        self._restart_warmup()

    def _restart_warmup(self, frames: int = 30) -> None:
        """重新进入「慢帧不算数」的观察期(显示/改尺寸后渲染目标要重建)。"""
        self._adapt_skip = max(int(getattr(self, "_adapt_skip", 0)), frames)
        self._slow_ticks = 0
        self._fast_ticks = 0

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # setFixedSize() can be delivered while a child is briefly hidden by
        # a parent layout. Restart on the resize edge as well as showEvent.
        self._ensure_animation_timer()

    # —— 鼠标处理（照搬 PetPlaceholder，保证 pet_window 拖动/eventFilter 行为不变）——

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._no_button_ticks = 0
            self._moved = False
            self._press_pos = event.globalPosition().toPoint()
            self._on_drag_window(event.globalPosition().toPoint(), True)
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            if not event.buttons() & Qt.MouseButton.LeftButton or not left_button_down():
                end_drag(self)
                event.accept()
                return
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
        end_drag(self, event.globalPosition().toPoint())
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
        end_drag(self, event.globalPosition().toPoint())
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
