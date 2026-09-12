"""桌宠空间入口。

PySide 继续负责桌面窗口和 Python 逻辑；React 桌宠空间由 QWebEngineView 承载，
通过 QWebChannel 调用 WorkspaceManager、成员配置和任务服务。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QVBoxLayout

from . import (
    agent_session_service,
    decision_cards,
    event_bus,
)
from . import members as members_store
from .agent_host import get_agent_host
from .member_edit_dialog import MemberEditDialog


_TASK_EVENT_TYPES = {
    "task.created",
    "task.updated",
    "task.started",
    "task.completed",
    "task.failed",
    "task.stopped",
    "task.removed",
}


MISSING_FRONTEND_HTML = r"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>桌宠空间前端未构建</title>
  <style>
    html, body { height: 100%; margin: 0; }
    body {
      display: grid;
      place-items: center;
      background: #11151d;
      color: #eef2f7;
      font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    }
    main { max-width: 620px; padding: 36px; line-height: 1.8; }
    code { color: #8db8ff; }
  </style>
</head>
<body>
  <main>
    <h1>桌宠空间前端尚未构建</h1>
    <p>请在 <code>ui/</code> 目录运行 <code>npm run build</code>，然后重新打开桌宠空间。</p>
  </main>
</body>
</html>
"""


def _frontend_url() -> QUrl | None:
    dev_url = os.environ.get("PERSONAI_TASK_CANVAS_URL", "").strip()
    if dev_url:
        return QUrl(dev_url)
    dist_index = Path(__file__).resolve().parent.parent / "ui" / "dist" / "index.html"
    if dist_index.is_file():
        return QUrl.fromLocalFile(str(dist_index))
    return None


class _TaskCanvasBridge(QObject):
    """QWebChannel bridge：给 React 桌宠空间提供同步快照和动作。"""
    snapshotChanged = Signal(str)
    agentEvent = Signal(str)
    _sessionEventReceived = Signal(str)
    _taskEventReceived = Signal()

    def __init__(self, manager, window: QDialog) -> None:
        super().__init__(window)
        self._manager = manager
        self._window = window
        manager_changed = getattr(manager, "canvas_changed", None)
        if manager_changed is not None:
            manager_changed.connect(self._publish_snapshot)
        self._sessionEventReceived.connect(self._publish_session_event)
        self._taskEventReceived.connect(self._publish_snapshot)
        self._unsubscribe_sessions = agent_session_service.subscribe_session_events(
            lambda event: self._sessionEventReceived.emit(self._json(event))
        )
        self._unsubscribe_tasks = event_bus.subscribe(
            lambda _event: self._taskEventReceived.emit(),
            event_types=set(_TASK_EVENT_TYPES),
        )
        # 知识库(决策卡)变化 → 走快照通道刷新前端(卡片就在 snapshot.knowledge 里)。
        self._unsubscribe_knowledge = event_bus.subscribe(
            lambda _event: self._taskEventReceived.emit(),
            event_types={"knowledge.updated"},
        )
        # 注意:不在 finished(关窗)时退订——窗口现在只是隐藏、WebEngine 保活,
        # 隐藏期间也要继续收更新,否则重开后是陈旧画面。退订在 _teardown_web。

    def _snapshot(self) -> dict:
        helpers = []
        for helper in members_store.list_members():
            item = dict(helper)
            avatar = item.get("avatar")
            if isinstance(avatar, dict):
                avatar_kind = str(avatar.get("kind") or "")
                avatar_path = str(avatar.get("path") or "")
                if avatar_kind in {"image", "gif"} and avatar_path:
                    path = Path(avatar_path)
                    if path.is_file():
                        item["avatarUrl"] = QUrl.fromLocalFile(str(path)).toString()
            helpers.append(item)
        tasks = self._manager.task_overview() if self._manager is not None else []
        try:
            agent_targets = get_agent_host().list_agent_targets()
        except Exception:  # noqa: BLE001
            agent_targets = []
        sessions = agent_session_service.session_snapshot(recent_limit=60)
        return {
            "schemaVersion": 2,
            "helpers": helpers,
            "agentTargets": agent_targets,
            "tasks": tasks,
            "agentSessions": sessions,
            "workspace": agent_session_service.project_workspace(sessions["sessions"]),
            "knowledge": decision_cards.list_cards(limit=30),
        }

    def _json(self, payload: object) -> str:
        return json.dumps(payload, ensure_ascii=False)

    @Slot(result=str)
    def snapshot(self) -> str:
        return self._json(self._snapshot())

    @Slot(str, result=str)
    def removeKnowledge(self, card_id: str) -> str:
        """删除一张决策卡,返回最新快照(knowledge.updated 事件会再广播一次)。"""
        try:
            decision_cards.remove_card(str(card_id or ""))
        except Exception:  # noqa: BLE001
            pass
        return self.snapshot()


    @Slot()
    def _publish_snapshot(self) -> None:
        self.snapshotChanged.emit(self.snapshot())

    @Slot(str)
    def _publish_session_event(self, event_json: str) -> None:
        self.agentEvent.emit(event_json)
        try:
            event = json.loads(event_json)
        except (TypeError, json.JSONDecodeError):
            return
        event_type = str(event.get("type") or "") if isinstance(event, dict) else ""
        if (
            not event_type.startswith("agent.runtime.")
            or event_type == "agent.runtime.interaction"
        ):
            self._publish_snapshot()

    @Slot(int)
    def _cleanup(self, _result: int = 0) -> None:
        for attribute in ("_unsubscribe_sessions", "_unsubscribe_tasks", "_unsubscribe_knowledge"):
            unsubscribe = getattr(self, attribute, None)
            if unsubscribe is not None:
                setattr(self, attribute, None)
                try:
                    unsubscribe()
                except Exception:  # noqa: BLE001
                    pass

    def _full_session_detail(self, session_id: str) -> dict | None:
        detail = agent_session_service.get_session_detail(
            session_id,
            message_limit=500,
            turn_limit=500,
        )
        if detail is None:
            return None
        while detail["paging"]["hasMore"]:
            after_version = int(detail["paging"]["nextVersion"])
            updates = agent_session_service.get_session_updates(
                session_id,
                after_version=after_version,
                limit=500,
            )
            if updates is None or not updates["messages"]:
                break
            detail["messages"].extend(updates["messages"])
            detail["paging"].update(
                {
                    "nextVersion": updates["nextVersion"],
                    "latestVersion": updates["latestVersion"],
                    "hasMore": updates["hasMore"],
                }
            )
        detail["counts"]["messages"] = max(
            int(detail["counts"]["messages"]),
            len(detail["messages"]),
        )
        return detail

    @Slot(str, result=str)
    def sessionDetail(self, session_id: str) -> str:
        return self._json(self._full_session_detail(session_id))

    @Slot(str, int, int, result=str)
    def sessionUpdates(
        self,
        session_id: str,
        after_version: int,
        limit: int,
    ) -> str:
        return self._json(
            agent_session_service.get_session_updates(
                session_id,
                after_version=after_version,
                limit=limit,
            )
        )

    @Slot(str, result=str)
    def deleteSession(self, session_id: str) -> str:
        """Remove an orphaned or finished session after UI confirmation."""
        try:
            ok = agent_session_service.delete_session(str(session_id or "").strip())
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return self._json({"ok": bool(ok), "error": error, "snapshot": self._snapshot()})

    @Slot(str, str, bool, int, result=str)
    def listSessions(
        self,
        status: str,
        kind: str,
        include_children: bool,
        limit: int,
    ) -> str:
        return self._json(
            agent_session_service.list_session_cards(
                status=status,
                kind=kind,
                include_children=include_children,
                limit=limit,
            )
        )

    @Slot(str, result=str)
    def cancelSession(self, session_id: str) -> str:
        result = agent_session_service.dispatch_session_command(session_id, "cancel")
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, result=str)
    def continueSession(
        self,
        session_id: str,
        content: str,
        client_submit_id: str,
    ) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "input",
            content=content,
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, str, str, result=str)
    def respondInteraction(
        self,
        session_id: str,
        interaction_id: str,
        decision: str,
        content: str,
        client_submit_id: str,
    ) -> str:
        result = agent_session_service.respond_session_interaction(
            session_id,
            interaction_id,
            decision,
            content=content,
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, str, result=str)
    def appendDiscussionInstruction(
        self,
        session_id: str,
        content: str,
        target: str,
        client_submit_id: str,
    ) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "append_instruction",
            content=content,
            target=target,
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def pauseDiscussion(self, session_id: str, client_submit_id: str) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "pause",
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def resumeDiscussion(self, session_id: str, client_submit_id: str) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "resume",
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, result=str)
    def retryDiscussionAgent(
        self,
        session_id: str,
        agent_id: str,
        client_submit_id: str,
    ) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "retry_agent",
            agent_id=agent_id,
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def reconvergeDiscussion(
        self,
        session_id: str,
        client_submit_id: str,
    ) -> str:
        result = agent_session_service.dispatch_session_command(
            session_id,
            "reconverge",
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def createTask(self, title: str, desc: str) -> str:
        if self._manager is not None:
            self._manager.create_canvas_task(title, desc)
        return self.snapshot()

    @Slot(str, result=str)
    def startTask(self, task_id: str) -> str:
        if self._manager is not None:
            start_canvas_task = getattr(self._manager, "start_canvas_task", None)
            if callable(start_canvas_task):
                start_canvas_task(task_id)
        return self.snapshot()

    @Slot(str, result=str)
    def stopTask(self, task_id: str) -> str:
        if self._manager is not None:
            stop_canvas_task = getattr(self._manager, "stop_canvas_task", None)
            if callable(stop_canvas_task):
                stop_canvas_task(task_id)
        return self.snapshot()

    @Slot(str, result=str)
    def removeTask(self, task_id: str) -> str:
        """删除一个委托:运行中的先停再删。task.removed 事件会再刷一次快照。"""
        from . import task_service

        tid = str(task_id or "")
        try:
            if self._manager is not None:
                stop_canvas_task = getattr(self._manager, "stop_canvas_task", None)
                if callable(stop_canvas_task):
                    stop_canvas_task(tid)
        except Exception:  # noqa: BLE001 — 停不下来也要能删
            pass
        try:
            task_service.remove_task(tid, source="task_canvas")
        except Exception:  # noqa: BLE001
            pass
        return self.snapshot()

    @Slot(str, str, result=str)
    def attachHelperToTask(self, member_id: str, task_id: str) -> str:
        member = members_store.get_member(member_id)
        if self._manager is not None and member is not None:
            self._manager.attach_member_to_task(member_id, task_id)
        return self.snapshot()

    @Slot(result=str)
    def addHelper(self) -> str:
        MemberEditDialog(self._window).exec()
        return self.snapshot()

    @Slot(str, result=str)
    def editHelper(self, member_id: str) -> str:
        member = members_store.get_member(member_id)
        if member is not None:
            MemberEditDialog(self._window, member).exec()
        return self.snapshot()


class TaskCanvasWindow(QDialog):
    """Web 桌宠空间窗口。"""

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle("桌宠空间")
        self.resize(1180, 760)
        self.setMinimumSize(960, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.view = QWebEngineView(self)
        root.addWidget(self.view, 1)

        self.channel = QWebChannel(self.view.page())
        self.bridge = _TaskCanvasBridge(manager, self)
        self.channel.registerObject("taskBridge", self.bridge)
        self.view.page().setWebChannel(self.channel)
        frontend = _frontend_url()
        if frontend is not None:
            self.view.load(frontend)
        else:
            self.view.setHtml(
                MISSING_FRONTEND_HTML,
                QUrl("https://personai.local/task-canvas/"),
            )

    def reject(self) -> None:
        """Esc/点 X 关闭 = 只隐藏窗口,WebEngine 保活,下次打开秒开。

        不能写成 self.close():QDialog::closeEvent 内部会再调 reject(),
        嵌套 close() 撞上重入保护后关闭会被 ignore 掉。super().reject()
        走 done(Rejected):正规隐藏 + 发 finished。

        之前这里是 拆除+deleteLater(关一次重载一次 React/Phaser),打开
        明显卡;改为保活后重开是瞬时的。真正拆 WebEngine 只在应用退出
        (tray.shutdown → _teardown_web → destroyed 让托盘丢引用重建)。
        隐藏期间事件订阅保持,画面不会陈旧。
        """
        super().reject()

    def _teardown_web(self) -> None:
        """同步拆掉 WebEngine：停掉加载、断开 channel，再删 page/view。

        WebEngine 的渲染进程若在退出时还挂着页面，会拖住主进程退不出去。
        deleteLater 在 aboutToQuit 阶段不会被事件循环处理，所以这里显式删。
        注意不要在拆除时 setUrl(about:blank)——那会在删除前又发起一次异步
        导航，渲染进程反而更晚才能歇下来。幂等：重复调用直接返回。
        """
        view = getattr(self, "view", None)
        if view is None:
            return
        self.view = None
        bridge = getattr(self, "bridge", None)
        channel = getattr(self, "channel", None)
        self.bridge = None
        self.channel = None
        if bridge is not None:
            try:
                bridge._cleanup()
            except Exception:  # noqa: BLE001
                pass
        if channel is not None and bridge is not None:
            try:
                channel.deregisterObject(bridge)
            except Exception:  # noqa: BLE001
                pass
        try:
            view.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            page = view.page()
        except Exception:  # noqa: BLE001
            page = None
        if page is not None:
            try:
                page.setWebChannel(None)
            except Exception:  # noqa: BLE001
                pass
        try:
            layout = self.layout()
            if layout is not None:
                layout.removeWidget(view)
            view.hide()
            view.setParent(None)
        except Exception:  # noqa: BLE001
            pass
        if page is not None:
            try:
                page.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        try:
            view.deleteLater()
        except Exception:  # noqa: BLE001
            pass
