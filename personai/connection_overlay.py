"""连线覆盖层：全屏透明，画桌宠之间的连接线 + 拉线预览线。

自身鼠标穿透（WindowTransparentForInput）——不抢任何点击，命中检测交给
WorkspaceManager 用屏幕几何判定。只负责"画线"这一件事。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget


class ConnectionOverlay(QWidget):
    """画已建立连接 + 当前拉线预览。

    pet_lookup() 返回 {agent_id: AgentPet}，connections() 返回 [(id_a, id_b)]，
    由 manager 提供，覆盖层只读它们来取锚点画线。
    """

    def __init__(
        self,
        pet_lookup: Callable[[], dict],
        connections: Callable[[], list],
        card_lookup: Optional[Callable[[], dict]] = None,
        task_links: Optional[Callable[[], dict]] = None,
    ) -> None:
        super().__init__()
        self._pet_lookup = pet_lookup
        self._connections = connections
        # 任务卡:card_lookup() → {task_id: TaskCard},task_links() → {task_id: [member_id]}
        self._card_lookup = card_lookup or (lambda: {})
        self._task_links = task_links or (lambda: {})
        self._preview: Optional[tuple[QPoint, QPoint]] = None  # (起点, 当前鼠标)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._fit_screen()

    def _fit_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        self.setGeometry(screen.geometry())

    # —— 拉线预览 ——

    def set_preview(self, start: QPoint, current: QPoint) -> None:
        self._preview = (start, current)
        self.update()

    def clear_preview(self) -> None:
        self._preview = None
        self.update()

    def refresh(self) -> None:
        self.update()

    # —— 绘制 ——

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        origin = self.geometry().topLeft()  # 把屏幕坐标转成本控件局部坐标

        pets = self._pet_lookup()
        # 桌宠↔桌宠：帮手 tint 实线
        for id_a, id_b in self._connections():
            pa, pb = pets.get(id_a), pets.get(id_b)
            if pa is None or pb is None:
                continue
            tint = QColor(pa.member.get("tint") or "#8cb4ff")
            pen = QPen(tint, 3)
            painter.setPen(pen)
            a = pa.anchor_point() - origin
            b = pb.anchor_point() - origin
            painter.drawLine(a, b)

        # 桌宠↔任务卡：金色虚线（视觉上区别于宠↔宠实线）
        cards = self._card_lookup()
        for task_id, member_ids in self._task_links().items():
            card = cards.get(task_id)
            if card is None or not card.isVisible():
                continue
            pen = QPen(QColor("#f4d06f"), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            card_anchor = card.anchor_point() - origin
            for member_id in member_ids:
                pet = pets.get(member_id)
                if pet is None:
                    continue
                painter.drawLine(pet.anchor_point() - origin, card_anchor)

        # 拉线预览：虚线
        if self._preview is not None:
            start, current = self._preview
            pen = QPen(QColor("#aaccff"), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(start - origin, current - origin)
