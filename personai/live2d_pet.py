"""Live2D 主桌宠立绘控件（PetSprite 的 drop-in 替身）。

对外接口与 pet_sprite.PetSprite 完全一致——构造签名、set_animation、setFixedDisplaySize、
animation_name、以及自带的拖动/点击/右键处理——所以 window_pet 只需在构造处二选一，
其余调用点（约 10 处 set_animation / setFixedDisplaySize、eventFilter）一律不用改。

渲染走 Live2DRenderer（离屏 FBO→QImage），本控件是普通 QWidget，在半透明无边框窗里
靠 QPainter 合成，不会黑底。模型加载失败 / 渲染器不可用时句柄为 None，paintEvent 画透明，
不崩——真正的回退（换回 PetSprite）由 window_pet 在构造时决定。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter
from PySide6.QtWidgets import QWidget

from .live2d_render import Live2DRenderer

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

# 立绘默认宽高比（无模型 canvas 信息时用）：竖向，贴近半身像。
_DEFAULT_ASPECT = 208 / 192  # 与 Doro 单格一致，保证替换后版面不跳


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
        self._handle = self._renderer.load_model(model_path)
        self._on_drag_window = on_drag_window
        self._on_click = on_click
        self._on_context_menu = on_context_menu
        self._dragging = False
        self._moved = False
        self._press_pos: Optional[QPoint] = None
        self._animation_name = "idle"
        self._motion_map = dict(_DEFAULT_MOTION_MAP)

        # 宽高比：优先用模型 canvas，否则默认竖向。
        self._aspect = _DEFAULT_ASPECT
        if self._handle and self._handle.canvas_w > 0 and self._handle.canvas_h > 0:
            self._aspect = self._handle.canvas_h / self._handle.canvas_w

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30fps，与 PetSprite 同量级
        self._timer.timeout.connect(self.update)
        self._timer.start()

        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)  # 未按键也收 move 事件 → 眼神跟随
        self.setFixedDisplaySize(size)

    @property
    def loaded(self) -> bool:
        """模型是否真的加载成功（window_pet 可据此决定是否回退）。"""
        return self._handle is not None

    # —— 与 PetSprite 同名接口 ——

    def setFixedDisplaySize(self, size: int) -> None:  # noqa: N802 兼容 PetSprite
        self._size = size
        height = round(size * self._aspect)
        self.setFixedSize(size, height)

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

    # —— 绘制 ——

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._handle is None:
            return  # 透明：实际不会走到（window_pet 会回退 PetSprite），仅防御
        dpr = self.devicePixelRatioF()
        pw = max(1, int(round(self.width() * dpr)))
        ph = max(1, int(round(self.height() * dpr)))
        image = self._renderer.render(self._handle, pw, ph)
        if image is None or image.isNull():
            return
        image.setDevicePixelRatio(dpr)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(0, 0, image)

    # —— 可见性：隐藏时停渲染，省 GL（反作弊隐藏桌宠期间不空跑）——

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        if not self._timer.isActive():
            self._timer.start()
        super().showEvent(event)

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
            if self._press_pos is not None:
                delta = pos - self._press_pos
                if abs(delta.x()) > 4 or abs(delta.y()) > 4:
                    self._moved = True
            self._on_drag_window(pos, False)
            event.accept()
            return
        # 未拖动时让模型眼神跟随鼠标。Live2D Drag 期望归一化坐标：
        # x∈[-1,1] 左→右，y∈[-1,1] 下→上（屏幕 y 向下，故取负）。
        w = max(1, self.width())
        h = max(1, self.height())
        local = event.position()
        nx = local.x() / w * 2.0 - 1.0
        ny = -(local.y() / h * 2.0 - 1.0)
        self._renderer.drag(self._handle, nx, ny)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        was_click = self._dragging and not self._moved
        self._dragging = False
        self._press_pos = None
        self._on_drag_window(event.globalPosition().toPoint(), None)
        if was_click and self._on_click is not None:
            self._on_click()
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if self._on_context_menu is not None:
            self._on_context_menu(event.globalPos())
            event.accept()
