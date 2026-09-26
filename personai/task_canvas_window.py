"""桌宠空间入口。

PySide 继续负责桌面窗口和 Python 逻辑；React 桌宠空间由 QWebEngineView 承载，
通过 QWebChannel 调用 WorkspaceManager、成员配置和任务服务。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QStackedWidget, QVBoxLayout

from . import (
    decision_cards,
    event_bus,
    stats,
    theme_presets,
)
from . import members as members_store
from .agent_harness import HarnessRuntime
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


_artifact_check_gate = threading.BoundedSemaphore(1)


class _TaskCanvasBridge(QObject):
    """QWebChannel bridge：给 React 桌宠空间提供同步快照和动作。"""
    snapshotChanged = Signal(str)
    agentEvent = Signal(str)
    artifactChecked = Signal(str)
    workspaceNavigation = Signal(str)
    _sessionEventReceived = Signal(str)
    _taskEventReceived = Signal()

    def __init__(self, manager, window: QDialog) -> None:
        super().__init__(window)
        self._manager = manager
        self._window = window
        self._harness = HarnessRuntime()
        self._snapshot_timer = QTimer(self)
        self._snapshot_timer.setSingleShot(True)
        self._snapshot_timer.setInterval(150)
        self._snapshot_timer.timeout.connect(self._flush_snapshot)
        self._snapshot_active = True
        self._snapshot_pending = False
        self._delta_timer = QTimer(self)
        self._delta_timer.setSingleShot(True)
        self._delta_timer.setInterval(50)
        self._delta_timer.timeout.connect(self._flush_runtime_deltas)
        self._pending_deltas: list[dict] = []
        manager_changed = getattr(manager, "canvas_changed", None)
        if manager_changed is not None:
            manager_changed.connect(self._publish_snapshot)
        self._sessionEventReceived.connect(self._publish_session_event)
        self._taskEventReceived.connect(self._publish_snapshot)
        self._unsubscribe_sessions = self._harness.subscribe(
            None, lambda event: self._sessionEventReceived.emit(self._json(event)),
            raw=True,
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
        from .assistant_identity import ASSISTANT_TARGET_ID, assistant_identity

        helpers = []
        for helper in members_store.list_members(seed_defaults=False):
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
            agent_targets = [get_agent_host().get_agent_target(ASSISTANT_TARGET_ID)]
        except Exception:  # noqa: BLE001
            agent_targets = []
        overview = self._harness.overview(recent_limit=60)
        return {
            "schemaVersion": 2,
            "assistant": assistant_identity(),
            "helpers": helpers,
            "agentTargets": agent_targets,
            "tasks": tasks,
            "agentSessions": {"counts": overview["counts"], "sessions": overview["sessions"]},
            "workspace": overview["workspace"],
            "knowledge": decision_cards.list_cards(limit=30),
            "theme": theme_presets.snapshot_theme(),
        }

    def _json(self, payload: object) -> str:
        return json.dumps(payload, ensure_ascii=False)

    @Slot(result=str)
    def snapshot(self) -> str:
        return self._json(self._snapshot())

    @Slot(str, result=str)
    def openSettings(self, page_key: str) -> str:
        from .settings_center import SETTINGS_PAGES

        if page_key not in SETTINGS_PAGES:
            return self._json({"ok": False, "reason": "未知的设置页面"})
        try:
            self._window.show_settings(page_key)
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "reason": str(exc)})
        return self._json({"ok": True})

    @Slot(result=str)
    def workspacePage(self) -> str:
        return self._json({"page": getattr(self._window, "_workspace_page", "")})

    @Slot(str, result=str)
    def removeKnowledge(self, card_id: str) -> str:
        """删除一张决策卡,返回最新快照(knowledge.updated 事件会再广播一次)。"""
        try:
            decision_cards.remove_card(str(card_id or ""))
        except Exception:  # noqa: BLE001
            pass
        return self.snapshot()

    @Slot(str, str, result=str)
    def setTheme(self, preset_id: str, mode: str) -> str:
        """切换外观预设/明暗,返回最新快照。

        立即走 _publish_snapshot_now 而非等 debounce,让顶栏切换即时可见;
        设置页改动也会经同一路径推到这里,两边始终同源。
        """
        theme_presets.save_ui_theme(str(preset_id or ""), str(mode or ""))
        self._publish_snapshot_now()
        return self.snapshot()

    @Slot(int, result=str)
    def dashboardStats(self, days: int) -> str:
        """仪表盘统计。按需拉取,不进快照。

        快照是 150ms 防抖高频推送的,而这里要做 14 天的全表分桶扫描,
        放进快照等于每次刷新都全表扫一遍。仪表盘只在打开/手动刷新时调。
        """
        from . import stats as stats_service

        try:
            return self._json({"ok": True, "stats": stats_service.stats_overview(int(days))})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "reason": str(exc), "stats": None})

    @Slot(int, result=str)
    def usageStats(self, days: int) -> str:
        """token 用量统计。与 dashboardStats 同样是按需拉取,不进快照。"""
        from . import usage_stats as usage_service

        try:
            return self._json({"ok": True, "stats": usage_service.usage_overview(int(days))})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "reason": str(exc), "stats": None})


    @Slot()
    def _publish_snapshot(self) -> None:
        self._snapshot_pending = True
        if self._snapshot_active and not self._snapshot_timer.isActive():
            self._snapshot_timer.start()

    @Slot()
    def _publish_snapshot_now(self) -> None:
        """Immediate path for explicit UI actions; event bursts use debounce."""
        self._snapshot_pending = False
        self._snapshot_timer.stop()
        if self._snapshot_active:
            self.snapshotChanged.emit(self.snapshot())

    @Slot()
    def _flush_snapshot(self) -> None:
        if not self._snapshot_active or not self._snapshot_pending:
            return
        self._snapshot_pending = False
        self.snapshotChanged.emit(self.snapshot())

    def set_snapshot_active(self, active: bool) -> None:
        self._snapshot_active = active
        # Hidden windows retain live state for reopening, at a lower refresh rate.
        self._delta_timer.setInterval(50 if active else 250)
        if active:
            self._flush_runtime_deltas()
            self._publish_snapshot()
        else:
            self._snapshot_timer.stop()

    @Slot(str)
    def _publish_session_event(self, event_json: str) -> None:
        try:
            event = json.loads(event_json)
        except (TypeError, json.JSONDecodeError):
            return
        event_type = str(event.get("type") or "") if isinstance(event, dict) else ""
        payload = event.get("payload") if isinstance(event, dict) else None
        if (
            event_type == "agent.runtime.delta"
            and isinstance(payload, dict)
            and payload.get("sessionId")
            and isinstance(payload.get("text"), str)
        ):
            # Coalesce adjacent chunks of the same turn. Never cross a control,
            # reset, persisted-message or terminal event, or another session.
            previous = self._pending_deltas[-1] if self._pending_deltas else None
            if previous and all(
                previous["payload"].get(key) == payload.get(key)
                for key in ("sessionId", "turnId")
            ):
                previous["payload"]["text"] += payload["text"]
            else:
                self._pending_deltas.append(event)
            if not self._delta_timer.isActive():
                self._delta_timer.start()
            return
        self._flush_runtime_deltas()
        self.agentEvent.emit(event_json)
        if event_type in {"agent.tool.updated", "agent.artifact.updated"}:
            return  # The selected execution panel consumes this bounded update.
        if event_type == "agent.runtime.interaction":
            interaction = (event.get("payload") or {}).get("interaction") or {}
            if interaction.get("type") == "tool_call":
                return  # Legacy live progress is not a structural session change.
        if (
            not event_type.startswith("agent.runtime.")
            or event_type == "agent.runtime.interaction"
        ):
            self._publish_snapshot()

    @Slot()
    def _flush_runtime_deltas(self) -> None:
        self._delta_timer.stop()
        pending, self._pending_deltas = self._pending_deltas, []
        for event in pending:
            self.agentEvent.emit(self._json(event))

    @Slot(int)
    def _cleanup(self, _result: int = 0) -> None:
        self._snapshot_timer.stop()
        self._delta_timer.stop()
        self._pending_deltas.clear()
        self._snapshot_active = False
        self._snapshot_pending = False
        for attribute in ("_unsubscribe_sessions", "_unsubscribe_tasks", "_unsubscribe_knowledge"):
            unsubscribe = getattr(self, attribute, None)
            if unsubscribe is not None:
                setattr(self, attribute, None)
                try:
                    unsubscribe()
                except Exception:  # noqa: BLE001
                    pass

    def _full_session_detail(self, session_id: str) -> dict | None:
        detail = self._harness.detail(
            session_id,
            message_limit=500,
            turn_limit=500,
        )
        if detail is None:
            return None
        while detail["paging"]["hasMore"]:
            after_version = int(detail["paging"]["nextVersion"])
            updates = self._harness.messages(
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

    @Slot(str, int, int, result=str)
    def artifacts(self, session_id: str, before: int, limit: int) -> str:
        try:
            return self._json(self._harness.artifacts(session_id, before=before, limit=limit))
        except Exception:
            return self._json(None)

    @Slot(str, str, result=str)
    def artifactEvidence(self, session_id: str, artifact_id: str) -> str:
        try:
            return self._json(self._harness.artifact_evidence(session_id, artifact_id))
        except Exception:
            return self._json(None)

    @Slot(str, str, str, result=str)
    def verifyArtifact(self, session_id: str, artifact_id: str, request_id: str) -> str:
        return self._artifact_job(session_id, artifact_id, request_id, self._harness.verify_artifact)

    @Slot(str, str, str, result=str)
    def artifactContent(self, session_id: str, artifact_id: str, request_id: str) -> str:
        """Bounded plain-text read of one delivered file; same single-worker gate as checks."""
        return self._artifact_job(session_id, artifact_id, request_id, self._harness.artifact_content)

    def _artifact_job(self, session_id: str, artifact_id: str, request_id: str, job) -> str:
        if not request_id or len(request_id) > 100 or not _artifact_check_gate.acquire(blocking=False):
            return self._json({'ok': False, 'reason': 'check_busy'})
        def work():
            try:
                result = job(session_id, artifact_id)
            except Exception:
                result = {'ok': False, 'reason': 'check_failed'}
            finally:
                _artifact_check_gate.release()
            try:
                self.artifactChecked.emit(self._json({'requestId': request_id, 'sessionId': session_id, **result}))
            except RuntimeError:
                pass
        try:
            threading.Thread(target=work, name='artifact-check', daemon=True).start()
        except Exception:
            _artifact_check_gate.release()
            return self._json({'ok': False, 'reason': 'check_failed'})
        return self._json({'ok': True})

    @Slot(str, result=str)
    def sessionDetail(self, session_id: str) -> str:
        return self._json(self._full_session_detail(session_id))

    @Slot(str, int, int, result=str)
    def toolExecutions(self, session_id: str, before: int, limit: int) -> str:
        try:
            return self._json(self._harness.tool_executions(session_id, before=before, limit=limit))
        except Exception:  # Qt exceptions do not reject the JavaScript callback.
            return self._json(None)  # The panel shows an explicit retryable read error.

    @Slot(str, int, int, result=str)
    def sessionUpdates(
        self,
        session_id: str,
        after_version: int,
        limit: int,
    ) -> str:
        return self._json(
            self._harness.messages(
                session_id,
                after_version=after_version,
                limit=limit,
            )
        )

    @Slot(str, result=str)
    def deleteSession(self, session_id: str) -> str:
        """Remove an orphaned or finished session after UI confirmation."""
        try:
            ok = self._harness.delete(str(session_id or "").strip())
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
            self._harness.list_runs(
                status=status,
                kind=kind,
                include_children=include_children,
                limit=limit,
            )
        )

    @Slot(str, result=str)
    def cancelSession(self, session_id: str) -> str:
        result = self._harness.cancel(session_id)
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, result=str)
    def continueSession(
        self,
        session_id: str,
        content: str,
        client_submit_id: str,
    ) -> str:
        result = self._harness.send(
            session_id,
            command_type="input",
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
        result = self._harness.respond_interaction(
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
        result = self._harness.send(
            session_id,
            command_type="append_instruction",
            content=content,
            target=target,
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def pauseDiscussion(self, session_id: str, client_submit_id: str) -> str:
        result = self._harness.send(
            session_id,
            command_type="pause",
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def resumeDiscussion(self, session_id: str, client_submit_id: str) -> str:
        result = self._harness.send(
            session_id,
            command_type="resume",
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
        result = self._harness.send(
            session_id,
            command_type="retry_agent",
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
        result = self._harness.send(
            session_id,
            command_type="reconverge",
            client_submit_id=client_submit_id,
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def beginEvaluation(self, session_id: str, criteria_json: str) -> str:
        """Open acceptance for the current completed output (idempotent)."""
        criteria = self._decode_list(criteria_json)
        result = self._harness.begin_evaluation(
            session_id, criteria=criteria, evaluator_id="desktop-user",
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, str, result=str)
    def submitEvaluation(
        self,
        session_id: str,
        status: str,
        results_json: str,
        summary: str,
    ) -> str:
        """Record the user's verdict; refused when the output moved on."""
        result = self._harness.submit_evaluation(
            session_id,
            status=status,
            results=self._decode_list(results_json),
            summary=summary,
            evaluator_id="desktop-user",
        )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, result=str)
    def autoReview(self, session_id: str) -> str:
        """Ask the automatic reviewer to judge the current output in the background.

        The verdict arrives through agent.evaluation.updated, which refreshes
        the snapshot; the user can re-judge afterwards.
        """
        from .services.auto_review_service import request_review

        result = request_review(str(session_id or "").strip(), source="desktop")
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def reworkRequest(self, session_id: str, note: str) -> str:
        """Preview the follow-up delegation without creating anything."""
        return self._json(self._harness.rework_request(session_id, note=note))

    @Slot(str, str, result=str)
    def createReworkTask(self, session_id: str, note: str) -> str:
        """Create a rework delegation in the inbox; the user starts it."""
        request = self._harness.rework_request(session_id, note=note)
        if not request.get("ok") or self._manager is None:
            return self._json({"result": request, "snapshot": self._snapshot()})
        task = self._manager.create_canvas_task(request["title"], request["desc"],
            **({'plan_first': True} if request.get('planFirst') else {}),
            **({"task_contract": request["taskContract"]} if request.get("taskContract") else {}))
        task_id = str(task.get("id") or "")
        result = {**request, "reason": "rework_task_created", "taskId": task_id}
        return self._json({"result": result, "snapshot": self._snapshot()})

    @staticmethod
    def _decode_list(raw: str) -> list:
        try:
            value = json.loads(raw or "[]")
        except (TypeError, json.JSONDecodeError):
            return []
        return value if isinstance(value, list) else []

    @Slot(str, str, result=str)
    def createTask(self, title: str, desc: str) -> str:
        if self._manager is not None:
            self._manager.create_canvas_task(title, desc)
        return self.snapshot()

    @Slot(str, str, str, result=str)
    def createConfirmedTask(self, title: str, desc: str, contract_json: str) -> str:
        """Validate before creating anything. This does not start execution or grant permissions."""
        try:
            from .task_contract import normalize_contract
            contract = normalize_contract(json.loads(contract_json))
            if not (title.strip() or desc.strip()):
                raise ValueError("请填写任务目标")
            if self._manager is None:
                raise ValueError("桌宠空间尚未就绪")
            task = self._manager.create_canvas_task(title, desc, task_contract=contract)
            result = {"ok": True, "taskId": task["id"]}
        except (ValueError, TypeError) as exc:
            result = {"ok": False, "error": str(exc)}
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, result=str)
    def startTask(self, task_id: str) -> str:
        if self._manager is not None:
            start_canvas_task = getattr(self._manager, "start_canvas_task", None)
            if callable(start_canvas_task):
                start_canvas_task(task_id)
        return self.snapshot()

    @Slot(str, str, str, result=str)
    def createPlannedTask(self, title: str, desc: str, contract_json: str) -> str:
        from .task_contract import normalize_contract
        try:
            contract = normalize_contract(json.loads(contract_json))
            if not (title.strip() or desc.strip()) or len(title + desc) > 15998:
                raise ValueError('请填写任务目标，标题和内容合计不超过 15998 字')
            if self._manager is None:
                raise ValueError('桌宠空间尚未就绪')
            task = self._manager.create_canvas_task(title, desc, task_contract=contract, plan_first=True)
            result = {'ok': True, 'taskId': task['id']}
        except (ValueError, TypeError) as exc:
            result = {'ok': False, 'error': str(exc)}
        return self._json({'result': result, 'snapshot': self._snapshot()})

    @Slot(str, int, str, str, result=str)
    def reviewTaskPlan(self, task_id: str, revision: int, action: str, feedback: str) -> str:
        from . import task_planning
        try:
            if self._manager is None:
                raise ValueError('桌宠空间尚未就绪')
            if action == 'generate':
                self._manager.plan_canvas_task(task_id, revision, feedback)
            elif action == 'approve':
                if not self._manager.approve_canvas_plan(task_id, revision):
                    raise ValueError('启动结果未确认，请查看工作动态，不要重复批准')
            elif action == 'cancel':
                task_planning.cancel(task_id, revision)
            else:
                raise ValueError('未知计划操作')
            result = {'ok': True, 'taskId': task_id}
        except (ValueError, TypeError) as exc:
            result = {'ok': False, 'error': str(exc)}
        return self._json({'result': result, 'snapshot': self._snapshot()})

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

    settings_created = Signal(object)

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self.settings_center = None
        self._workspace_page = ""
        # A close only hides this cached workspace. Teardown is explicit at exit.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowTitle("桌宠空间")
        self.resize(1180, 760)
        self.setMinimumSize(960, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._content_stack = QStackedWidget(self)
        root.addWidget(self._content_stack, 1)
        self.view = QWebEngineView(self)
        self._content_stack.addWidget(self.view)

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

    def show_settings(self, page_key: str = "models") -> None:
        from .settings_center import SettingsCenter

        if self.settings_center is None:
            self.settings_center = SettingsCenter(self)
            self.settings_center.workspace_requested.connect(self.show_workspace)
            self._content_stack.addWidget(self.settings_center)
            self.settings_created.emit(self.settings_center)
        self.settings_center.open_page(page_key)
        self._content_stack.setCurrentWidget(self.settings_center)
        if self.bridge is not None:
            self.bridge.set_snapshot_active(False)

    def show_workspace(self, page_key: str = "") -> None:
        if self.view is None:
            return
        if page_key and page_key not in {"dashboard", "workspace", "tasks", "archive"}:
            raise ValueError("Unknown workspace page")
        self._content_stack.setCurrentWidget(self.view)
        if self.bridge is not None:
            if page_key:
                self._workspace_page = page_key
                self.bridge.workspaceNavigation.emit(page_key)
            self.bridge.set_snapshot_active(self.isVisible())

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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.bridge is not None:
            self.bridge.set_snapshot_active(self._content_stack.currentWidget() is self.view)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self.bridge is not None:
            self.bridge.set_snapshot_active(False)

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
            self._content_stack.removeWidget(view)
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
