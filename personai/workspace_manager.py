"""工作模式工作区管理器：桌面多桌宠 + 连线触发讨论。

职责：
- 生成/收起桌面上的 AgentPet（一个成员一只）。
- 维护连接覆盖层，处理「从连接点拉线到另一只桌宠」的手势 → 建立连接 → 起讨论。
- 把讨论引擎的流式回调按 member_id 路由到对应桌宠的气泡（_PetDiscussionBridge）。
- hide_all/show_all 供反作弊统一躲藏。

线程模型：讨论引擎在后台线程回调，_PetDiscussionBridge 用 Signal 把它们
marshal 回主线程（与 discussion_window._Signals 同机制）。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QObject, QPoint, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QInputDialog

from . import discussion as discussion_engine
from .agent_pet import AgentPet
from .connection_overlay import ConnectionOverlay


class _PetDiscussionBridge(QObject):
    """一场两桌宠讨论的信号桥：后台线程回调 → 主线程更新对应桌宠气泡。"""

    sig_speaker_start = Signal(str, str)
    sig_delta = Signal(str, str)
    sig_speaker_done = Signal(str, str)
    sig_summary = Signal(str)
    sig_error = Signal(str)
    sig_finished = Signal()

    def __init__(self, pets: dict, on_finished_cb) -> None:
        super().__init__()
        self._pets = pets  # {member_id: AgentPet}（引用 manager 的注册表）
        self._on_finished_cb = on_finished_cb
        self._last_speaker: Optional[str] = None
        self._handle = None

        self.sig_speaker_start.connect(self._on_speaker_start)
        self.sig_delta.connect(self._on_delta)
        self.sig_speaker_done.connect(self._on_speaker_done)
        self.sig_summary.connect(self._on_summary)
        self.sig_error.connect(self._on_error)
        self.sig_finished.connect(self._on_finished)

    def start(self, topic: str, participants: list[dict], mode: str) -> None:
        events = discussion_engine.DiscussionEvents(
            on_speaker_start=self.sig_speaker_start.emit,
            on_delta=self.sig_delta.emit,
            on_speaker_done=self.sig_speaker_done.emit,
            on_summary=self.sig_summary.emit,
            on_error=self.sig_error.emit,
            on_finished=self.sig_finished.emit,
            # on_moderator 先丢弃（气泡 UX 无合适位置）
        )
        self._handle = discussion_engine.run_discussion(
            topic, participants, events, mode=mode
        )

    def cancel(self) -> None:
        if self._handle is not None:
            self._handle.cancel()

    # —— 槽（主线程）——

    def _on_speaker_start(self, member_id: str, name: str) -> None:
        self._last_speaker = member_id
        pet = self._pets.get(member_id)
        if pet is not None:
            pet.bubble_start()

    def _on_delta(self, member_id: str, text: str) -> None:
        pet = self._pets.get(member_id)
        if pet is not None:
            pet.bubble_delta(text)

    def _on_speaker_done(self, member_id: str, full: str) -> None:
        pet = self._pets.get(member_id)
        if pet is not None:
            pet.bubble_finish(full)

    def _on_summary(self, text: str) -> None:
        # 总结显示在最后发言的那只桌宠上（非流式一整段）。
        pet = self._pets.get(self._last_speaker) if self._last_speaker else None
        if pet is not None:
            pet.bubble_oneshot("📋 " + text)

    def _on_error(self, msg: str) -> None:
        pet = self._pets.get(self._last_speaker) if self._last_speaker else None
        if pet is not None:
            pet.bubble_oneshot("⚠ " + msg)

    def _on_finished(self) -> None:
        self._handle = None
        if self._on_finished_cb:
            self._on_finished_cb(self)


class WorkspaceManager(QObject):
    """工作模式的桌面工作区。app 持有一个实例。"""

    def __init__(self, mode: str = "work") -> None:
        super().__init__()
        self._mode = mode
        self._pets: dict[str, AgentPet] = {}
        self._connections: list[tuple[str, str]] = []
        self._bridges: list[_PetDiscussionBridge] = []
        self._overlay = ConnectionOverlay(
            pet_lookup=lambda: self._pets,
            connections=lambda: self._connections,
        )
        # 拉线手势状态
        self._link_from: Optional[AgentPet] = None

    # —— 桌宠生命周期 ——

    def spawn_pet(self, member: dict, pos: Optional[QPoint] = None) -> Optional[AgentPet]:
        """生成一只桌宠。同一成员已存在则不重复生成（返回 None）。"""
        if member["id"] in self._pets:
            return None
        pet = AgentPet(
            member,
            on_moved=self._overlay.refresh,
            on_link_start=self._on_link_start,
            on_link_move=self._on_link_move,
            on_link_release=self._on_link_release,
            on_close=self.remove_pet,
            on_disconnect=self._disconnect_pet,
        )
        self._pets[member["id"]] = pet
        if pos is None:
            pos = self._next_spawn_pos()
        pet.move(pos)
        if not self._overlay.isVisible():
            self._overlay.show()
        pet.show()
        self._overlay.refresh()
        return pet

    def remove_pet(self, pet: AgentPet) -> None:
        aid = pet.agent_id
        # 断掉它参与的连接（并 cancel 对应讨论）
        for conn in [c for c in self._connections if aid in c]:
            self._drop_connection(conn)
        self._pets.pop(aid, None)
        pet.close()
        pet.deleteLater()
        self._overlay.refresh()

    def _next_spawn_pos(self) -> QPoint:
        """简单错开放置，避免重叠。"""
        geo = QGuiApplication.primaryScreen().availableGeometry()
        n = len(self._pets)
        x = geo.left() + 120 + (n * 160) % max(1, geo.width() - 300)
        y = geo.top() + 160 + (n * 40) % 200
        return QPoint(x, y)

    # —— 拉线手势 ——

    def _on_link_start(self, pet: AgentPet, global_pos: QPoint) -> None:
        self._link_from = pet
        self._overlay.set_preview(pet.connector_point(), global_pos)

    def _on_link_move(self, global_pos: QPoint) -> None:
        if self._link_from is not None:
            self._overlay.set_preview(self._link_from.connector_point(), global_pos)

    def _on_link_release(self, pet: AgentPet, global_pos: QPoint) -> None:
        self._overlay.clear_preview()
        src = self._link_from
        self._link_from = None
        if src is None:
            return
        target = self._pet_at(global_pos, exclude=src)
        if target is None or target.agent_id == src.agent_id:
            return
        self.connect(src.agent_id, target.agent_id)

    def _pet_at(self, global_pos: QPoint, exclude: Optional[AgentPet] = None) -> Optional[AgentPet]:
        """屏幕坐标命中哪只桌宠（覆盖层穿透，靠几何判定）。"""
        for pet in self._pets.values():
            if exclude is not None and pet.agent_id == exclude.agent_id:
                continue
            if pet.frameGeometry().contains(global_pos):
                return pet
        return None

    # —— 连接 + 讨论 ——

    def connect(self, id_a: str, id_b: str) -> bool:
        if id_a == id_b:
            return False
        if self._has_connection(id_a, id_b):
            return False
        pa, pb = self._pets.get(id_a), self._pets.get(id_b)
        if pa is None or pb is None:
            return False

        topic = self._ask_topic(pa, pb)
        if not topic:
            return False

        self._connections.append((id_a, id_b))
        self._overlay.refresh()

        bridge = _PetDiscussionBridge(self._pets, on_finished_cb=self._on_bridge_finished)
        self._bridges.append(bridge)
        bridge.start(topic, [pa.member, pb.member], self._mode)
        return True

    def _ask_topic(self, pa: AgentPet, pb: AgentPet) -> str:
        text, ok = QInputDialog.getText(
            None,
            "让它俩讨论",
            f"让「{pa.member.get('name','')}」和「{pb.member.get('name','')}」讨论什么？",
        )
        return text.strip() if ok else ""

    def _has_connection(self, id_a: str, id_b: str) -> bool:
        return any({id_a, id_b} == {c[0], c[1]} for c in self._connections)

    def _drop_connection(self, conn: tuple[str, str]) -> None:
        if conn in self._connections:
            self._connections.remove(conn)
            self._overlay.refresh()

    def _disconnect_pet(self, pet: AgentPet) -> None:
        aid = pet.agent_id
        for conn in [c for c in self._connections if aid in c]:
            self._drop_connection(conn)
        # 取消仍在跑的讨论（保守起见全部 cancel，已结束的 cancel 无副作用）
        for b in self._bridges:
            b.cancel()
        self._overlay.refresh()

    def _on_bridge_finished(self, bridge: _PetDiscussionBridge) -> None:
        if bridge in self._bridges:
            self._bridges.remove(bridge)

    # —— 反作弊统一躲藏 ——

    def hide_all(self) -> None:
        self._overlay.hide()
        for pet in self._pets.values():
            pet.hide()

    def show_all(self) -> None:
        if self._pets:
            self._overlay.show()
            for pet in self._pets.values():
                pet.show()
            self._overlay.refresh()

    def shutdown(self) -> None:
        for b in self._bridges:
            b.cancel()
        for pet in list(self._pets.values()):
            pet.close()
            pet.deleteLater()
        self._pets.clear()
        self._connections.clear()
        self._overlay.close()

    # —— 查询（给抽屉/测试用）——

    def has_pet(self, member_id: str) -> bool:
        return member_id in self._pets

    @property
    def connections(self) -> list[tuple[str, str]]:
        return list(self._connections)
