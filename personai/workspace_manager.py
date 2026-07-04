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

import threading
from typing import Callable, Optional

from PySide6.QtCore import Qt, QObject, QPoint, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QInputDialog

from . import discussion as discussion_engine
from . import memory
from . import workspace_tasks
from .agent_pet import AgentPet
from .connection_overlay import ConnectionOverlay
from .provider_client import resolve_model_config_by_id, stream_chat
from .task_card import TaskCard

from .log import get_logger

_log = get_logger("workspace_manager")


class _PetDiscussionBridge(QObject):
    """一场多桌宠讨论的信号桥：后台线程回调 → 主线程更新对应桌宠气泡。

    participant_ids 标记本桥涉及哪些成员，供按需取消（不再一刀切 cancel 全部）。
    summary_target/error_target 给定时（任务卡讨论），总结/错误改投到那里，
    而不是最后发言的桌宠气泡。
    """

    sig_speaker_start = Signal(str, str)
    sig_delta = Signal(str, str)
    sig_speaker_done = Signal(str, str)
    sig_summary = Signal(str)
    sig_error = Signal(str)
    sig_finished = Signal()

    def __init__(
        self,
        pets: dict,
        participant_ids: set,
        on_finished_cb,
        *,
        summary_target: Optional[Callable[[str], None]] = None,
        error_target: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__()
        self._pets = pets  # {member_id: AgentPet}（引用 manager 的注册表）
        self.participant_ids = set(participant_ids)
        self._on_finished_cb = on_finished_cb
        self._summary_target = summary_target
        self._error_target = error_target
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
        if self._summary_target is not None:
            self._summary_target(text)
            return
        # 无指定目标（宠↔宠讨论）：总结落在最后发言的桌宠气泡上。
        pet = self._pets.get(self._last_speaker) if self._last_speaker else None
        if pet is not None:
            pet.bubble_oneshot("📋 " + text)

    def _on_error(self, msg: str) -> None:
        if self._error_target is not None:
            self._error_target(msg)
            return
        pet = self._pets.get(self._last_speaker) if self._last_speaker else None
        if pet is not None:
            pet.bubble_oneshot("⚠ " + msg)

    def _on_finished(self) -> None:
        self._handle = None
        if self._on_finished_cb:
            self._on_finished_cb(self)


class _TaskRunBridge(QObject):
    """单桌宠独立执行任务：后台 stream_chat → 主线程更新气泡 + 回填结果。

    与 _PetDiscussionBridge 同构（信号 marshal）。1 只宠挂到任务上时用它，
    宠的 persona 当系统提示，任务标题+描述当用户消息，流式进气泡，最终文本回卡。
    """

    sig_start = Signal()
    sig_delta = Signal(str)
    sig_done = Signal(str)
    sig_error = Signal(str)

    def __init__(
        self,
        pet: AgentPet,
        on_done: Callable[[str], None],
        on_error: Callable[[str], None],
        on_finished_cb: Callable[["_TaskRunBridge"], None],
    ) -> None:
        super().__init__()
        self._pet = pet
        self.participant_ids = {pet.agent_id}
        self._on_done = on_done
        self._on_error = on_error
        self._on_finished_cb = on_finished_cb
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.sig_start.connect(self._pet.bubble_start)
        self.sig_delta.connect(self._pet.bubble_delta)
        self.sig_done.connect(self._on_thread_done)
        self.sig_error.connect(self._on_thread_error)

    def start(self, task: dict, mode: str) -> None:
        member = self._pet.member
        name = member.get("name", "")
        persona = (member.get("persona") or "").strip()
        title = (task.get("title") or "").strip()
        desc = (task.get("desc") or "").strip()
        system = (
            f"你是「{name}」。" + (f"立场/职责：{persona}\n" if persona else "\n")
            + "请独立完成用户交给你的任务，直接给出可用的结果，不要寒暄。控制在 600 字以内。"
        )
        user = title + (("\n\n" + desc) if desc else "")
        cfg = resolve_model_config_by_id(member.get("providerId"))  # None → 走默认解析

        def worker() -> None:
            self.sig_start.emit()
            try:
                full = stream_chat(
                    [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    mode=mode,
                    config=cfg,
                    on_delta=self.sig_delta.emit,
                    should_stop=self._stop.is_set,
                    max_tokens=800,
                    timeout=60.0,
                )
            except Exception as e:  # noqa: BLE001
                self.sig_error.emit(str(e))
                return
            self.sig_done.emit(full)

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()

    def _on_thread_done(self, full: str) -> None:
        self._pet.bubble_finish(full)
        self._on_done(full)
        self._finish()

    def _on_thread_error(self, msg: str) -> None:
        self._pet.bubble_oneshot("⚠ " + msg)
        self._on_error(msg)
        self._finish()

    def _finish(self) -> None:
        if self._on_finished_cb:
            self._on_finished_cb(self)


class WorkspaceManager(QObject):
    """工作模式的桌面工作区。app 持有一个实例。"""

    def __init__(self, mode: str = "work") -> None:
        super().__init__()
        self._mode = mode
        self._pets: dict[str, AgentPet] = {}
        self._connections: list[tuple[str, str]] = []
        self._bridges: list = []  # _PetDiscussionBridge | _TaskRunBridge
        # 任务卡态
        self._cards: dict[str, TaskCard] = {}          # {task_id: TaskCard}
        self._task_links: dict[str, list[str]] = {}    # {task_id: [member_id]}
        self._task_bridges: dict[str, object] = {}     # {task_id: 该任务当前的桥}
        self._overlay = ConnectionOverlay(
            pet_lookup=lambda: self._pets,
            connections=lambda: self._connections,
            card_lookup=lambda: self._cards,
            task_links=lambda: self._task_links,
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
        # 断掉它参与的宠↔宠连接
        for conn in [c for c in self._connections if aid in c]:
            self._drop_connection(conn)
        # 从所有任务链接里摘掉它；若某个正在跑的任务因此没宠了则取消
        self._detach_pet_from_all_tasks(aid)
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
        # 先看是否落在任务卡上 → 挂载到任务（任务文本即话题，不弹输入框）
        card = self._card_at(global_pos)
        if card is not None:
            self.attach_pet_to_task(src.agent_id, card.task_id)
            return
        # 否则落在另一只桌宠上 → 原有的宠↔宠讨论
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

    def _card_at(self, global_pos: QPoint) -> Optional[TaskCard]:
        """屏幕坐标命中哪张任务卡。"""
        for card in self._cards.values():
            if card.frameGeometry().contains(global_pos):
                return card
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

        bridge = _PetDiscussionBridge(
            self._pets, {id_a, id_b}, on_finished_cb=self._on_bridge_finished
        )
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
        # 只取消涉及这只宠的桥（不再一刀切 cancel 全部）
        for b in list(self._bridges):
            if aid in getattr(b, "participant_ids", set()):
                b.cancel()
        self._detach_pet_from_all_tasks(aid)
        self._overlay.refresh()

    def _on_bridge_finished(self, bridge) -> None:
        if bridge in self._bridges:
            self._bridges.remove(bridge)

    # —— 任务卡 ——

    def create_task_card(self, title: str = "", desc: str = "") -> TaskCard:
        """新建一张任务卡并摆到桌面。"""
        task = workspace_tasks.add_task(title, desc, pos=self._next_card_pos_list())
        return self._spawn_card(task)

    def restore_task_cards(self) -> None:
        """从存储恢复任务卡（幂等：已在桌面的跳过）。进入工作模式时调。"""
        for task in workspace_tasks.list_tasks():
            if task["id"] not in self._cards:
                self._spawn_card(task)

    def _spawn_card(self, task: dict) -> TaskCard:
        card = TaskCard(
            task,
            on_moved=self._overlay.refresh,
            on_pos_committed=lambda tid, p: workspace_tasks.update_task(tid, pos=[p.x(), p.y()]),
            on_start=self._start_task,
            on_stop=self._stop_task,
            on_close=self._remove_card,
            on_edited=lambda tid, t, d: workspace_tasks.update_task(tid, title=t, desc=d),
            on_remember=self._remember_task,
        )
        self._cards[task["id"]] = card
        pos = task.get("pos") or [200, 200]
        card.move(QPoint(int(pos[0]), int(pos[1])))
        card.set_linked_count(len(self._task_links.get(task["id"], [])))
        if not self._overlay.isVisible():
            self._overlay.show()
        card.show()
        self._overlay.refresh()
        return card

    def _next_card_pos_list(self) -> list[int]:
        geo = QGuiApplication.primaryScreen().availableGeometry()
        n = len(self._cards)
        x = geo.right() - 340 - (n * 40) % 200
        y = geo.top() + 150 + (n * 60) % max(1, geo.height() - 400)
        return [x, y]

    def attach_pet_to_task(self, member_id: str, task_id: str) -> bool:
        """把一只宠挂到任务上（去重）。链接只在开始时读取，运行中挂载也允许。"""
        if task_id not in self._cards or member_id not in self._pets:
            return False
        links = self._task_links.setdefault(task_id, [])
        if member_id in links:
            return False
        links.append(member_id)
        self._cards[task_id].set_linked_count(len(links))
        self._overlay.refresh()
        return True

    def _start_task(self, task_id: str) -> None:
        card = self._cards.get(task_id)
        if card is None:
            return
        linked = [m for m in self._task_links.get(task_id, []) if m in self._pets]
        if not linked:
            card.set_linked_count(0)
            return
        # 用卡上最新标题/描述（用户可能刚编辑）
        task = {"id": task_id, "title": card.current_title(), "desc": card.current_desc()}
        card.begin_running()

        def on_done(text: str) -> None:
            card.finish(text, "done")
            workspace_tasks.update_task(task_id, result=text, status="done")

        def on_error(msg: str) -> None:
            card.finish(msg, "error")
            workspace_tasks.update_task(task_id, result=msg, status="error")

        if len(linked) == 1:
            bridge = _TaskRunBridge(
                self._pets[linked[0]], on_done, on_error, self._on_task_bridge_finished
            )
            self._register_task_bridge(task_id, bridge)
            bridge.start(task, self._mode)
        else:
            topic = task["title"] + (("\n" + task["desc"]) if task["desc"] else "")
            bridge = _PetDiscussionBridge(
                self._pets,
                set(linked),
                on_finished_cb=self._on_task_bridge_finished,
                summary_target=on_done,
                error_target=on_error,
            )
            self._register_task_bridge(task_id, bridge)
            bridge.start(topic, [self._pets[m].member for m in linked], self._mode)

    def _register_task_bridge(self, task_id: str, bridge) -> None:
        bridge._task_id = task_id  # 反查用
        self._bridges.append(bridge)  # 纳入 shutdown 统一 cancel
        self._task_bridges[task_id] = bridge

    def _on_task_bridge_finished(self, bridge) -> None:
        if bridge in self._bridges:
            self._bridges.remove(bridge)
        task_id = getattr(bridge, "_task_id", None)
        if task_id and self._task_bridges.get(task_id) is bridge:
            self._task_bridges.pop(task_id, None)
            # 若被中途取消（卡还停在运行态），回落 pending
            card = self._cards.get(task_id)
            if card is not None and card._status == "running":
                card.set_status("pending")

    def _stop_task(self, task_id: str) -> None:
        bridge = self._task_bridges.get(task_id)
        if bridge is not None:
            bridge.cancel()

    def _remove_card(self, card: TaskCard) -> None:
        task_id = card.task_id
        bridge = self._task_bridges.get(task_id)
        if bridge is not None:
            bridge.cancel()
        workspace_tasks.remove_task(task_id)
        self._task_links.pop(task_id, None)
        self._cards.pop(task_id, None)
        card.close()
        card.deleteLater()
        self._overlay.refresh()

    def _remember_task(self, task_id: str, title: str, result: str) -> None:
        try:
            memory.remember_conclusion(title or "任务", result, source="task")
        except Exception as e:  # noqa: BLE001
            _log.warning(f"任务结论存入记忆失败: {e}")

    def _detach_pet_from_all_tasks(self, member_id: str) -> None:
        """一只宠被收起/断开时，从所有任务链接里摘掉；正在跑且因此空了的任务取消。"""
        for task_id, links in list(self._task_links.items()):
            if member_id not in links:
                continue
            links.remove(member_id)
            card = self._cards.get(task_id)
            if card is not None:
                card.set_linked_count(len(links))
            if not links and task_id in self._task_bridges:
                self._task_bridges[task_id].cancel()

    # —— 反作弊统一躲藏 ——

    def hide_all(self) -> None:
        self._overlay.hide()
        for pet in self._pets.values():
            pet.hide()
        for card in self._cards.values():
            card.hide()

    def show_all(self) -> None:
        if self._pets or self._cards:
            self._overlay.show()
            for pet in self._pets.values():
                pet.show()
            for card in self._cards.values():
                card.show()
            self._overlay.refresh()

    def shutdown(self) -> None:
        for b in self._bridges:
            b.cancel()
        for pet in list(self._pets.values()):
            pet.close()
            pet.deleteLater()
        for card in list(self._cards.values()):
            card.close()
            card.deleteLater()
        self._pets.clear()
        self._connections.clear()
        self._cards.clear()
        self._task_links.clear()
        self._task_bridges.clear()
        self._overlay.close()

    # —— 查询（给抽屉/测试用）——

    def has_pet(self, member_id: str) -> bool:
        return member_id in self._pets

    def has_card(self, task_id: str) -> bool:
        return task_id in self._cards

    @property
    def task_links(self) -> dict:
        return {k: list(v) for k, v in self._task_links.items()}

    @property
    def connections(self) -> list[tuple[str, str]]:
        return list(self._connections)
