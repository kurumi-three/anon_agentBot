"""委托小屋：把能力帮手拖到委托卡上执行。

保留 MeetingPanel 类名是为了兼容托盘和主桌宠的既有调用链；呈现上是
桌宠旁边的轻量委托面板。

画布控件见 meeting_room_widgets。
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import discussion as discussion_engine
from . import member_profiles
from . import members as members_store
from . import memory
from . import prompt_protocols
from . import workspace_tasks
from .provider_client import resolve_model_config_by_id, stream_chat
from .meeting_room_widgets import (
    APP_BG,
    SIDEBAR_BG,
    TOPBAR_BG,
    _MemberDragItem,
    _RoomAgent,
    _RoomCanvas,
    _RoomSignals,
    _RoomTaskCard,
    _StopHandle,
    _TaskListItem,
)

class MeetingPanel(QWidget):
    """委托小屋入口。"""

    status_changed = Signal(str, str)  # stage, message
    result_ready = Signal(str, str)    # task title, result
    desktop_workspace_requested = Signal()

    def __init__(self, parent=None, *, mode: str = "default") -> None:
        super().__init__(None)
        self._mode = "default"
        self._members: list[dict] = []
        self.agents: dict[str, _RoomAgent] = {}
        self.tasks: dict[str, _RoomTaskCard] = {}
        self._task_list_items: dict[str, _TaskListItem] = {}
        self._selected_task_id: Optional[str] = None
        self.task_links: dict[str, list[str]] = {}
        self._handles: dict[str, object] = {}
        self._cancelled: set[str] = set()
        self._last_summary: dict[str, str] = {}

        self._signals = _RoomSignals()
        self._signals.speaker_start.connect(self._on_speaker_start)
        self._signals.delta.connect(self._on_delta)
        self._signals.speaker_done.connect(self._on_speaker_done)
        self._signals.summary.connect(self._on_summary)
        self._signals.error.connect(self._on_error)
        self._signals.finished.connect(self._on_finished)

        self.setWindowTitle("委托小屋")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(860, 620)
        self._build_ui()
        self._reload_members()
        self._restore_tasks()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            f"QWidget{{font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI'; background:{APP_BG};}}"
            "QScrollArea{background:transparent; border:none;}"
            "QScrollBar:vertical{background:transparent; width:7px;}"
            "QScrollBar::handle:vertical{background:#243755; border-radius:3px;}"
            "QPushButton{background:#111823; color:#c8d3e3; border:1px solid #263347;"
            "border-radius:8px; padding:7px 10px; font-size:12px;}"
            "QPushButton:hover{background:#152033; border-color:#4a9de8; color:#eef4ff;}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        topbar = QWidget()
        topbar.setObjectName("taskRoomTopbar")
        topbar.setFixedHeight(0)
        topbar.setVisible(False)
        topbar.setStyleSheet(
            f"QWidget#taskRoomTopbar{{background:{TOPBAR_BG}; border-bottom:1px solid #182235;}}"
        )
        top_l = QHBoxLayout(topbar)
        top_l.setContentsMargins(16, 9, 18, 9)
        top_l.setSpacing(12)
        self.command_label = QLabel("委托小屋")
        self.command_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.command_label.setFixedWidth(280)
        self.command_label.setStyleSheet(
            "background:#11161f; color:#8e98aa; border:1px solid #262c38;"
            "border-radius:18px; padding:7px 18px; font-size:13px; font-weight:700;"
        )
        top_l.addStretch(1)
        top_l.addWidget(self.command_label)
        top_l.addStretch(1)
        refresh_btn = QPushButton("更新")
        refresh_btn.setFixedWidth(88)
        refresh_btn.clicked.connect(self._reload_members)
        top_l.addWidget(refresh_btn)
        add_btn = QPushButton("添加")
        add_btn.setFixedWidth(76)
        add_btn.clicked.connect(lambda: self._create_task())
        top_l.addWidget(add_btn)
        outer.addWidget(topbar)

        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        outer.addLayout(root, 1)

        sidebar = QWidget()
        sidebar.setFixedWidth(250)
        sidebar.setObjectName("taskRoomSidebar")
        sidebar.setStyleSheet(
            f"QWidget#taskRoomSidebar{{background:{SIDEBAR_BG}; border-right:1px solid #182235;}}"
        )
        side_l = QVBoxLayout(sidebar)
        side_l.setContentsMargins(16, 18, 16, 16)
        side_l.setSpacing(12)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = QLabel("委托小屋")
        title.setStyleSheet("color:#eef4ff; font-size:21px; font-weight:900; background:transparent;")
        title_row.addWidget(title)
        title_row.addStretch(1)
        side_add_btn = QPushButton("新委托")
        side_add_btn.setFixedWidth(72)
        side_add_btn.clicked.connect(lambda: self._create_task())
        title_row.addWidget(side_add_btn)
        side_l.addLayout(title_row)

        default_card = QWidget()
        default_card.setObjectName("defaultAgentCard")
        default_card.setStyleSheet(
            "QWidget#defaultAgentCard{background:#11161f; border:1px solid #242b39; border-radius:10px;}"
        )
        default_l = QVBoxLayout(default_card)
        default_l.setContentsMargins(12, 10, 12, 10)
        default_l.setSpacing(5)
        default_hint = QLabel("桌宠助手")
        default_hint.setStyleSheet("color:#7b8495; font-size:11px; font-weight:700; background:transparent;")
        default_name = QLabel("PersonAI")
        default_name.setStyleSheet("color:#eef4ff; font-size:14px; font-weight:900; background:transparent;")
        default_model = QLabel("会帮你叫帮手做事")
        default_model.setStyleSheet("color:#8b96a8; font-size:11px; font-weight:700; background:transparent;")
        default_l.addWidget(default_hint)
        default_l.addWidget(default_name)
        default_l.addWidget(default_model)
        side_l.addWidget(default_card)

        desktop_btn = QPushButton("桌面帮手")
        desktop_btn.setStyleSheet(
            "QPushButton{background:#211b2a; color:#ffc5e4; border:1px solid #3b304a;"
            "border-radius:8px; padding:7px 10px; font-size:12px; font-weight:800;}"
            "QPushButton:hover{background:#2b1a34; border-color:#d06fa9; color:#ffffff;}"
        )
        desktop_btn.clicked.connect(self.desktop_workspace_requested.emit)
        side_l.addWidget(desktop_btn)

        task_label_row = QHBoxLayout()
        task_label_row.setContentsMargins(0, 0, 0, 0)
        task_label_row.setSpacing(8)
        task_label = QLabel("委托")
        task_label.setStyleSheet("color:#a9b5c8; font-size:12px; font-weight:800; background:transparent;")
        task_label_row.addWidget(task_label)
        task_label_row.addStretch(1)
        task_count = QLabel("")
        task_count.setStyleSheet("color:#6f637b; font-size:10.5px; font-weight:800; background:transparent;")
        self.task_count_label = task_count
        task_label_row.addWidget(task_count)
        side_l.addLayout(task_label_row)

        self.task_list_host = QWidget()
        self.task_list_layout = QVBoxLayout(self.task_list_host)
        self.task_list_layout.setContentsMargins(0, 0, 0, 0)
        self.task_list_layout.setSpacing(6)
        self.task_list_layout.addStretch(1)
        task_scroll = QScrollArea()
        task_scroll.setWidgetResizable(True)
        task_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        task_scroll.setFixedHeight(154)
        task_scroll.setWidget(self.task_list_host)
        side_l.addWidget(task_scroll)

        label = QLabel("帮手")
        label.setStyleSheet("color:#a9b5c8; font-size:12px; font-weight:800; background:transparent;")
        side_l.addWidget(label)

        self.member_host = QWidget()
        self.member_layout = QVBoxLayout(self.member_host)
        self.member_layout.setContentsMargins(0, 0, 0, 0)
        self.member_layout.setSpacing(7)
        self.member_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self.member_host)
        side_l.addWidget(scroll, 1)

        self.status_label = QLabel("准备就绪")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#8b96a8; font-size:11px; background:transparent;")
        side_l.addWidget(self.status_label)
        root.addWidget(sidebar)

        self.canvas = _RoomCanvas(self)
        root.addWidget(self.canvas, 1)

    def present_near(self, anchor: QWidget | None = None) -> None:
        self._reload_members()
        self.show()
        self.raise_()
        if anchor is not None and not anchor.isHidden():
            geo = QApplication.primaryScreen().availableGeometry()
            ag = anchor.frameGeometry()
            x = min(max(ag.left() - self.width() - 16, geo.left() + 12), geo.right() - self.width() - 12)
            y = min(max(ag.top() - 80, geo.top() + 12), geo.bottom() - self.height() - 12)
            self.move(x, y)
        self.activateWindow()

    def set_mode(self, mode: str) -> None:
        self._mode = "default"

    def accept_external_member(self, member_id: str, global_pos: QPoint) -> bool:
        """接收从桌面拖进来的帮手桌宠。返回是否成功放入委托小屋。"""
        if not self.isVisible():
            return False
        canvas_pos = self.canvas.mapFromGlobal(global_pos)
        if not self.canvas.rect().contains(canvas_pos):
            return False
        self.add_member_to_room(member_id, canvas_pos)
        member = self._member(member_id)
        if member is not None:
            self.status_label.setText(f"已从桌面拖入：{member.get('name', '')}")
        self.raise_()
        return True

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._handles:
            self.hide()
            event.ignore()
            self.status_changed.emit("running", "委托小屋继续忙着")
            return
        super().closeEvent(event)

    def _reload_members(self) -> None:
        self._members = members_store.list_members()
        while self.member_layout.count() > 1:
            item = self.member_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        for member in self._members:
            self.member_layout.insertWidget(
                self.member_layout.count() - 1,
                _MemberDragItem(member, self.add_member_to_room),
            )

    def _restore_tasks(self) -> None:
        for task in workspace_tasks.list_tasks():
            if task["id"] not in self.tasks:
                self._create_task(task=task, select=False)
        if not self.tasks:
            self._create_task()
        elif self._selected_task_id not in self.tasks:
            self._select_task(next(iter(self.tasks)))
        self._refresh_canvas_stats()
        self._refresh_task_list()

    def _refresh_task_list(self) -> None:
        if not hasattr(self, "task_list_layout"):
            return
        for task_id in list(self._task_list_items):
            if task_id not in self.tasks:
                item = self._task_list_items.pop(task_id)
                item.close()
                item.deleteLater()
        for task_id, card in self.tasks.items():
            item = self._task_list_items.get(task_id)
            if item is None:
                item = _TaskListItem(task_id, self._select_task)
                self._task_list_items[task_id] = item
                self.task_list_layout.insertWidget(self.task_list_layout.count() - 1, item)
            item.update_view(
                card.display_title(),
                card.status_kind(),
                card.status_text(),
                card.list_summary(),
                task_id == self._selected_task_id,
            )
        self.task_count_label.setText(str(len(self.tasks)))

    def _select_task(self, task_id: str) -> None:
        card = self.tasks.get(task_id)
        if card is None:
            return
        self._selected_task_id = task_id
        for current_id, current in self.tasks.items():
            current.set_selected(current_id == task_id)
        card.raise_()
        self._arrange_task_partners(task_id)
        for member_id in self.task_links.get(task_id, []):
            agent = self.agents.get(member_id)
            if agent is not None:
                agent.raise_()
        self.status_label.setText(f"已选中：{card.display_title()}")
        self._refresh_task_list()
        self.canvas.update()

    def add_member_to_room(self, member_id: str, pos: Optional[QPoint]) -> None:
        member = self._member(member_id)
        if member is None:
            return
        if member_id in self.agents:
            agent = self.agents[member_id]
            if pos is not None:
                agent.move(self._bounded_canvas_pos(pos, agent.size()))
            agent.raise_()
            self._refresh_canvas_stats()
            self.canvas.update()
            return
        agent = _RoomAgent(
            member,
            self.canvas.update,
            self._link_start,
            self._link_move,
            self._link_release,
            self._remove_agent,
            self._agent_dropped,
        )
        agent.setParent(self.canvas)
        target = pos if pos is not None else self._next_agent_pos()
        agent.move(self._bounded_canvas_pos(target, agent.size()))
        self.agents[member_id] = agent
        agent.show()
        agent.raise_()
        self.status_label.setText(f"已放入：{member.get('name', '')}")
        self._refresh_canvas_stats()
        self.canvas.update()

    def _create_task(self, pos: Optional[QPoint] = None, task: Optional[dict] = None, select: bool = True) -> None:
        created = task is None
        if task is None:
            task = workspace_tasks.add_task()
        task_id = task["id"]
        if task_id in self.tasks:
            if select:
                self._select_task(task_id)
            return
        card = _RoomTaskCard(
            task_id,
            self._start_task,
            self._stop_task,
            self._remove_task,
            lambda tid=task_id: self._on_task_moved(tid),
            self._remember_task,
        )
        card.setParent(self.canvas)
        lodge_pos = task.get("lodgePos")
        if pos is not None:
            target = pos
        elif isinstance(lodge_pos, list) and len(lodge_pos) == 2:
            target = QPoint(int(lodge_pos[0]), int(lodge_pos[1]))
        else:
            target = self._next_task_pos()
        card.move(self._bounded_canvas_pos(target, card.size()))
        self.tasks[task_id] = card
        self.task_links[task_id] = []
        card.title_input.setText(task.get("title") or "")
        card.desc_input.setPlainText(task.get("desc") or "")
        card.title_input.textChanged.connect(lambda _text, tid=task_id: self._persist_task_text(tid))
        card.desc_input.textChanged.connect(lambda tid=task_id: self._persist_task_text(tid))
        result = task.get("result") or ""
        if result:
            if task.get("status") == "error":
                card.fail(result)
            else:
                card.finish(result)
        else:
            card.set_progress("等待开始" if card.task_text() else "等待填写委托")
        card.show()
        card.raise_()
        workspace_tasks.update_task(task_id, lodgePos=[card.x(), card.y()])
        if created:
            card.title_input.setFocus()
        if select:
            self._select_task(task_id)
        else:
            self._refresh_task_list()
        self._refresh_canvas_stats()
        self.canvas.update()

    def _persist_task_text(self, task_id: str) -> None:
        card = self.tasks.get(task_id)
        if card is None:
            return
        workspace_tasks.update_task(
            task_id,
            title=card.title_input.text().strip(),
            desc=card.desc_input.toPlainText().strip(),
        )
        if not card._running and not card._result:
            card.set_progress("等待开始" if card.task_text() else "等待填写委托")
        self._refresh_task_list()

    def _link_start(self, member_id: str, global_pos: QPoint) -> None:
        agent = self.agents.get(member_id)
        if agent is None:
            return
        self.canvas.set_preview(agent.center_point(), self.canvas.mapFromGlobal(global_pos))

    def _link_move(self, global_pos: QPoint) -> None:
        if self.canvas._preview is None:
            return
        start, _old = self.canvas._preview
        self.canvas.set_preview(start, self.canvas.mapFromGlobal(global_pos))

    def _link_release(self, member_id: str, global_pos: QPoint) -> None:
        self.canvas.set_preview(None, None)
        task_id = self.canvas.task_at_global(global_pos)
        if task_id is None:
            return
        self._connect_member_to_task(member_id, task_id)

    def _agent_dropped(self, member_id: str, global_pos: QPoint, agent_rect: QRect) -> None:
        task_id = self.canvas.task_at_global(global_pos)
        if task_id is None:
            task_id = self.canvas.task_intersecting_rect(agent_rect)
        if task_id is not None:
            self._connect_member_to_task(member_id, task_id)

    def _connect_member_to_task(self, member_id: str, task_id: str) -> None:
        if task_id in self._handles:
            self.status_label.setText("委托正在进行，先停止后再调整帮手")
            return
        links = self.task_links.setdefault(task_id, [])
        if member_id not in links:
            links.append(member_id)
        self._refresh_task_links(task_id)
        self._arrange_task_partners(task_id)
        self.status_label.setText("帮手已加入委托")
        self._refresh_canvas_stats()
        self.canvas.update()

    def _refresh_task_links(self, task_id: str) -> None:
        card = self.tasks.get(task_id)
        if card is None:
            return
        members = [self._member(mid) for mid in self.task_links.get(task_id, [])]
        card.set_linked_members([m for m in members if m is not None])

    def _refresh_canvas_stats(self) -> None:
        links = sum(len(v) for v in self.task_links.values())
        self.canvas.set_counts(len(self.agents), len(self.tasks), links)

    def _on_task_moved(self, task_id: str) -> None:
        self._arrange_task_partners(task_id)
        task = self.tasks.get(task_id)
        if task is not None:
            workspace_tasks.update_task(task_id, lodgePos=[task.x(), task.y()])
        self.canvas.update()

    def _arrange_task_partners(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            return
        links = [mid for mid in self.task_links.get(task_id, []) if mid in self.agents]
        for index, member_id in enumerate(links):
            agent = self.agents[member_id]
            if index < 3:
                target = QPoint(
                    task.x() - AGENT_W - 12,
                    task.y() + 34 + index * min(AGENT_H + 8, 124),
                )
            else:
                target = QPoint(
                    task.x() + 14 + (index - 3) * (AGENT_W - 6),
                    task.y() + task.height() + 12,
                )
            agent.move(self._bounded_canvas_pos(target, agent.size()))
            agent.raise_()

    def _remove_agent(self, member_id: str) -> None:
        if member_id in self._members_in_running_tasks():
            QMessageBox.information(self, "正在帮忙", "这个帮手正在处理委托，结束后再移出。")
            return
        agent = self.agents.pop(member_id, None)
        if agent is not None:
            agent.close()
            agent.deleteLater()
        for task_id, links in self.task_links.items():
            if member_id in links:
                links.remove(member_id)
                self._refresh_task_links(task_id)
        self._refresh_canvas_stats()
        self.canvas.update()

    def _remove_task(self, task_id: str) -> None:
        if task_id in self._handles:
            QMessageBox.information(self, "正在帮忙", "委托正在进行，先停止再删除。")
            return
        card = self.tasks.pop(task_id, None)
        self.task_links.pop(task_id, None)
        self._last_summary.pop(task_id, None)
        workspace_tasks.remove_task(task_id)
        if card is not None:
            card.close()
            card.deleteLater()
        if self._selected_task_id == task_id:
            self._selected_task_id = None
            if self.tasks:
                self._select_task(next(iter(self.tasks)))
        self._refresh_task_list()
        self._refresh_canvas_stats()
        self.canvas.update()

    def _start_task(self, task_id: str) -> None:
        card = self.tasks.get(task_id)
        if card is None:
            return
        text = card.task_text().strip()
        if not text:
            QMessageBox.information(self, "缺少委托", "先写委托标题或描述。")
            return
        member_ids = [mid for mid in self.task_links.get(task_id, []) if mid in self.agents]
        if not member_ids:
            QMessageBox.information(self, "还没叫帮手", "先把一个或多个帮手拖到委托卡上。")
            return
        participants = [self.agents[mid].member for mid in member_ids]
        self._cancelled.discard(task_id)
        self._last_summary.pop(task_id, None)
        workspace_tasks.update_task(
            task_id,
            title=card.title_input.text().strip(),
            desc=card.desc_input.toPlainText().strip(),
            status="pending",
            result="",
            lodgePos=[card.x(), card.y()],
        )
        card.begin_running(multi=len(participants) > 1)
        self._refresh_task_list()
        for mid in member_ids:
            self.agents[mid].set_state("等待")

        if len(participants) == 1:
            self._start_single(task_id, participants[0], text)
        else:
            self._start_discussion(task_id, participants, text)
        self.status_label.setText(f"进行中：{card.display_title()}")
        self.status_changed.emit("running", f"委托进行中：{card.display_title()}")

    def _start_single(self, task_id: str, member: dict, task_text: str) -> None:
        stop = threading.Event()
        self._handles[task_id] = _StopHandle(stop)
        cfg = resolve_model_config_by_id(member.get("providerId"))
        name = member.get("name", "")
        work_profile = member_profiles.member_work_prompt(
            member,
            fallback="按目标和约束处理委托",
        )
        system = prompt_protocols.build_worker_prompt(
            session_kind="legacy-task",
            session_id=f"legacy-task:{task_id}",
            agent_name=str(name or "能力帮手"),
            work_profile=work_profile,
            objective=task_text,
            peers="（单 Agent 执行）",
            assignment="独立处理当前委托卡，并返回可直接交付的结果。",
            output_contract=(
                "直接给出可交付结果，不寒暄；必要时列出假设、风险和下一步。"
                "控制在 900 字以内。"
            ),
        )

        def worker() -> None:
            start = time.perf_counter()
            self._signals.speaker_start.emit(task_id, member["id"], name)
            try:
                full = stream_chat(
                    [{"role": "system", "content": system}, {"role": "user", "content": task_text}],
                    mode="default",
                    config=cfg,
                    on_delta=lambda text: self._signals.delta.emit(task_id, member["id"], text),
                    should_stop=stop.is_set,
                    max_tokens=1100,
                    timeout=70.0,
                )
            except Exception as e:  # noqa: BLE001
                self._signals.error.emit(task_id, str(e))
                self._signals.finished.emit(task_id)
                return
            if stop.is_set():
                self._signals.finished.emit(task_id)
                return
            elapsed = time.perf_counter() - start
            result = full.strip() or f"委托已结束，但模型没有返回内容。（耗时 {elapsed:.1f}s）"
            self._signals.speaker_done.emit(task_id, member["id"], result)
            self._signals.summary.emit(task_id, result)
            self._signals.finished.emit(task_id)

        threading.Thread(target=worker, daemon=True).start()

    def _start_discussion(self, task_id: str, participants: list[dict], task_text: str) -> None:
        max_turns = max(4, min(8, len(participants) * 2 + 2))
        events = discussion_engine.DiscussionEvents(
            on_speaker_start=lambda mid, name: self._signals.speaker_start.emit(task_id, mid, name),
            on_delta=lambda mid, text: self._signals.delta.emit(task_id, mid, text),
            on_speaker_done=lambda mid, full: self._signals.speaker_done.emit(task_id, mid, full),
            on_summary=lambda text: self._signals.summary.emit(task_id, text),
            on_error=lambda msg: self._signals.error.emit(task_id, msg),
            on_finished=lambda: self._signals.finished.emit(task_id),
        )
        handle = discussion_engine.run_discussion(
            task_text,
            participants,
            events,
            max_turns=max_turns,
            mode="default",
            moderator_provider_id=discussion_engine.get_moderator_provider_id(),
        )
        self._handles[task_id] = handle

    def _stop_task(self, task_id: str) -> None:
        handle = self._handles.get(task_id)
        card = self.tasks.get(task_id)
        if handle is None:
            return
        self._cancelled.add(task_id)
        if card is not None:
            card.set_stopping()
            self._refresh_task_list()
        handle.cancel()
        self.status_changed.emit("running", "正在停止委托")

    def _on_speaker_start(self, task_id: str, member_id: str, name: str) -> None:
        agent = self.agents.get(member_id)
        if agent is not None:
            agent.start_turn()
        card = self.tasks.get(task_id)
        if card is not None:
            card.status_label.setText(f"{name} 执行中")
            card.set_member_state(member_id, "active")
            card.start_live_turn(name)
            self._refresh_task_list()

    def _on_delta(self, task_id: str, member_id: str, text: str) -> None:
        agent = self.agents.get(member_id)
        if agent is not None:
            agent.append_delta(text)
        card = self.tasks.get(task_id)
        if card is not None:
            card.append_live_delta(text)

    def _on_speaker_done(self, task_id: str, member_id: str, full: str) -> None:
        agent = self.agents.get(member_id)
        if agent is not None:
            agent.finish_turn(full)
        card = self.tasks.get(task_id)
        if card is not None:
            name = agent.member.get("name", "") if agent is not None else ""
            card.status_label.setText("整理结果中")
            card.set_member_state(member_id, "done")
            card.finish_live_turn(name, full)
            self._refresh_task_list()

    def _on_summary(self, task_id: str, text: str) -> None:
        self._last_summary[task_id] = text
        card = self.tasks.get(task_id)
        if card is not None:
            card.finish(text)
            workspace_tasks.update_task(
                task_id,
                title=card.title_input.text().strip(),
                desc=card.desc_input.toPlainText().strip(),
                status="done",
                result=text,
                lodgePos=[card.x(), card.y()],
            )
            self.status_label.setText(f"已完成：{card.display_title()}")
            self.status_changed.emit("done", f"委托完成：{card.display_title()}")
            self.result_ready.emit(card.display_title(), text)
            self._refresh_task_list()

    def _on_error(self, task_id: str, msg: str) -> None:
        card = self.tasks.get(task_id)
        if card is not None:
            card.fail(msg)
            workspace_tasks.update_task(
                task_id,
                title=card.title_input.text().strip(),
                desc=card.desc_input.toPlainText().strip(),
                status="error",
                result=msg,
                lodgePos=[card.x(), card.y()],
            )
        for member_id in self.task_links.get(task_id, []):
            agent = self.agents.get(member_id)
            if agent is not None:
                agent.show_error(msg)
        self.status_label.setText("委托出错")
        self.status_changed.emit("error", "委托出错")
        self._refresh_task_list()

    def _on_finished(self, task_id: str) -> None:
        self._handles.pop(task_id, None)
        if task_id in self._cancelled:
            self._cancelled.discard(task_id)
            card = self.tasks.get(task_id)
            if card is not None:
                card.reset_after_cancel()
                workspace_tasks.update_task(
                    task_id,
                    status="pending",
                    lodgePos=[card.x(), card.y()],
                )
            for member_id in self.task_links.get(task_id, []):
                agent = self.agents.get(member_id)
                if agent is not None:
                    agent.set_state("等待", "已停止")
            self.status_label.setText("委托已停止")
            self._refresh_canvas_stats()
            self._refresh_task_list()
            self.canvas.update()
            return
        if task_id not in self._last_summary:
            card = self.tasks.get(task_id)
            if card is not None and card._running:
                card.reset_after_cancel()
                self._refresh_task_list()
        self._refresh_canvas_stats()
        self.canvas.update()

    def _remember_task(self, task_id: str, topic: str, result: str) -> None:
        try:
            ok = memory.remember_conclusion(topic or "委托", result, source="commission-lodge")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(e))
            return
        if ok:
            self.status_label.setText("委托结果已存入长期记忆")

    def _member(self, member_id: str) -> Optional[dict]:
        return next((m for m in self._members if m["id"] == member_id), None)

    def _next_agent_pos(self) -> QPoint:
        n = len(self.agents)
        return QPoint(42 + (n % 4) * 126, 52 + (n // 4) * 148)

    def _next_task_pos(self) -> QPoint:
        n = len(self.tasks)
        return QPoint(360 + (n % 2) * 330, 70 + (n // 2) * 310)

    def _bounded_canvas_pos(self, pos: QPoint, size: QSize) -> QPoint:
        return QPoint(
            min(max(8, pos.x()), max(8, self.canvas.width() - size.width() - 8)),
            min(max(8, pos.y()), max(8, self.canvas.height() - size.height() - 8)),
        )

    def _members_in_running_tasks(self) -> set[str]:
        out: set[str] = set()
        for task_id in self._handles:
            out.update(self.task_links.get(task_id, []))
        return out
