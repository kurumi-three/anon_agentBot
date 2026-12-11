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
from PySide6.QtGui import QKeySequence
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineContextMenuRequest, QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QMenu, QStackedWidget, QVBoxLayout

from personai.memory import decision_cards
from personai.common import event_bus
from personai.common.log import get_logger
from personai.metrics import stats
from personai.desktop import theme_presets
from personai.workspace import members as members_store
from personai.agent.harness import HarnessRuntime
from personai.agent.host import get_agent_host
from personai.desktop.member_edit_dialog import MemberEditDialog

_log = get_logger("task_window")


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
    dist_index = Path(__file__).resolve().parents[2] / "ui" / "dist" / "index.html"
    if dist_index.is_file():
        return QUrl.fromLocalFile(str(dist_index))
    return None


from personai.admin.workbench import (
    apply_workspace_root,
    workspace_info_payload,
    workspace_items as _workspace_items,
)

_artifact_check_gate = threading.BoundedSemaphore(1)
# One balance read at a time; each asks every service's host and can take seconds.
_balance_gate = threading.BoundedSemaphore(1)
_message_image_gate = threading.BoundedSemaphore(2)
_compaction_gate = threading.BoundedSemaphore(1)


class _TaskCanvasBridge(QObject):
    """QWebChannel bridge：给 React 桌宠空间提供同步快照和动作。"""
    snapshotChanged = Signal(str)
    agentEvent = Signal(str)
    artifactChecked = Signal(str)
    messageImageLoaded = Signal(str)
    workspaceNavigation = Signal(str)
    settingsReady = Signal(str)
    settingsError = Signal(str)
    chatModelsChanged = Signal(str)
    balancesReady = Signal(str)
    compactionFinished = Signal(str)
    _modelSettingsReceived = Signal()
    _sessionEventReceived = Signal(str)
    _taskEventReceived = Signal()

    def __init__(self, manager, window: QDialog) -> None:
        super().__init__(window)
        self._manager = manager
        self._window = window
        self._settings_lock = threading.Lock()
        self._settings_pending: tuple[str, str] | None = None
        self._settings_worker_running = False
        self._settings_closed = False
        self._modelSettingsReceived.connect(self._publish_chat_models)
        self._unsubscribe_models = event_bus.subscribe(
            lambda event: (
                self._modelSettingsReceived.emit()
                if event['payload'].get('section') == 'models'
                else self._taskEventReceived.emit()
                if event['payload'].get('section') == 'behavior'
                else None
            ),
            event_types={'admin.settings_changed'},
        )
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
        from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID, assistant_identity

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
        overview = self._harness.overview(recent_limit=60, exclude_conversation_channel='pet')
        try:
            from personai.config import load_app_config
            composer_cfg = load_app_config().get("composer")
            busy_send_mode = (
                "steer"
                if isinstance(composer_cfg, dict) and composer_cfg.get("busySendMode") == "steer"
                else "queue"
            )
        except Exception:  # noqa: BLE001
            busy_send_mode = "queue"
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
            "busySendMode": busy_send_mode,
        }

    def _json(self, payload: object) -> str:
        return json.dumps(payload, ensure_ascii=False)

    @Slot(result=str)
    def snapshot(self) -> str:
        return self._json(self._snapshot())

    @Slot(result=str)
    def chatModels(self) -> str:
        from personai.admin.store import chat_models_snapshot
        try:
            return self._json({'ok': True, 'selection': chat_models_snapshot()})
        except Exception:
            return self._json({'ok': False, 'error': '无法读取模型配置，请稍后重试。'})

    @Slot(str, result=str)
    def sessionReasoning(self, session_id: str) -> str:
        from personai.agent.model_preferences import read
        return self._json(read(session_id))

    @Slot(str, str, int, result=str)
    def setSessionReasoning(self, session_id: str, effort: str, revision: int) -> str:
        from personai.agent.model_preferences import save
        return self._json(save(session_id, effort, revision))

    @Slot(str, str, result=str)
    def selectChatModel(self, provider_id: str, revision: str) -> str:
        from personai.admin.store import EditConflict, select_chat_model
        if self._settings_closed:
            return self._json({'ok': False, 'error': '工作台已关闭，请重新打开。'})
        try:
            return self._json({'ok': True, 'selection': select_chat_model(provider_id, revision)})
        except ValueError as exc:
            payload = json.loads(self.chatModels())
            payload.update(ok=False, error=str(exc), conflict=isinstance(exc, EditConflict))
            return self._json(payload)
        except Exception:
            return self._json({'ok': False, 'error': '模型切换未完成，请重新读取配置后重试。'})

    @Slot()
    def _publish_chat_models(self) -> None:
        if not self._settings_closed:
            self.chatModelsChanged.emit(self.chatModels())

    @Slot(str, str, result=str)
    def openSettings(self, page_key: str, request_id: str) -> str:
        from personai.admin.desktop import admin_url, page_target
        from personai.services.agent_api_service import get_agent_api_service

        if not request_id or len(request_id) > 100:
            return self._json({"ok": False, "reason": "无效的设置请求"})
        if page_target(page_key) is None:
            return self._json({"ok": False, "requestId": request_id, "reason": "未知的设置页面"})
        with self._settings_lock:
            if self._settings_closed:
                return self._json({"ok": False, "requestId": request_id, "reason": "桌宠空间已关闭"})
            # Fast path: when local Agent API is already warm, return URL synchronously without spawning a thread.
            service = get_agent_api_service()
            if service.running and getattr(service, "_admin_token", ""):
                try:
                    fast_url = admin_url(service, page_key, embedded=True)
                    return self._json({"ok": True, "requestId": request_id, "url": fast_url})
                except Exception:  # noqa: BLE001
                    pass
            # Retain the latest selection while one worker starts the API.
            self._settings_pending = (page_key, request_id)
            if self._settings_worker_running:
                return self._json({"ok": True, "requestId": request_id})
            self._settings_worker_running = True
        try:
            threading.Thread(target=self._load_settings, name="personai-settings-open", daemon=True).start()
        except RuntimeError:
            with self._settings_lock:
                self._settings_worker_running = False
                self._settings_pending = None
            return self._json({"ok": False, "requestId": request_id, "reason": "无法启动设置，请重试。"})
        return self._json({"ok": True, "requestId": request_id})

    def _load_settings(self) -> None:
        from personai.admin.desktop import ensure_admin_url

        while True:
            with self._settings_lock:
                if self._settings_closed or self._settings_pending is None:
                    self._settings_worker_running = False
                    return
                page_key, request_id = self._settings_pending
                self._settings_pending = None
            try:
                url = ensure_admin_url(page_key, embedded=True)
                payload = {"ok": True, "requestId": request_id, "url": url}
            except Exception as exc:  # noqa: BLE001
                reason = str(exc) if isinstance(exc, ValueError) else "无法启动设置，请查看运行日志。"
                payload = {"ok": False, "requestId": request_id, "reason": reason}
            with self._settings_lock:
                if self._settings_closed or self._settings_pending is not None:
                    continue
            try:
                signal = self.settingsReady if payload["ok"] else self.settingsError
                signal.emit(self._json(payload))
            except RuntimeError:
                # The WebEngine window can be destroyed during API startup.
                with self._settings_lock:
                    self._settings_closed = True
                    self._settings_pending = None

    @Slot(result=str)
    def workspacePage(self) -> str:
        page = str(getattr(self._window, "_workspace_page", "") or "")
        if page.startswith("settings:"):
            setattr(self._window, "_workspace_page", "")
        return self._json({"page": page})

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
        from personai.metrics import stats as stats_service

        try:
            return self._json({"ok": True, "stats": stats_service.stats_overview(int(days))})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "reason": str(exc), "stats": None})

    @Slot(bool, str, result=str)
    def providerBalances(self, refresh: bool, request_id: str) -> str:
        """余额卡片：在后台线程里查各服务商，结果从 balancesReady 带 requestId 回来。"""
        if not request_id or len(request_id) > 100 or not _balance_gate.acquire(blocking=False):
            return self._json({'ok': False, 'reason': 'busy'})

        def work():
            try:
                from personai.providers.balances import provider_balances
                result = {'ok': True, 'cards': provider_balances(refresh=bool(refresh))}
            except Exception:  # noqa: BLE001
                _log.warning('余额查询失败', exc_info=True)
                result = {'ok': False, 'reason': 'failed', 'cards': []}
            finally:
                _balance_gate.release()
            try:
                self.balancesReady.emit(self._json({'requestId': request_id, **result}))
            except RuntimeError:
                pass
        try:
            threading.Thread(target=work, name='provider-balances', daemon=True).start()
        except Exception:  # noqa: BLE001
            _balance_gate.release()
            return self._json({'ok': False, 'reason': 'failed'})
        return self._json({'ok': True})

    @Slot(int, result=str)
    def usageStats(self, days: int) -> str:
        """token 用量统计。与 dashboardStats 同样是按需拉取,不进快照。"""
        from personai.metrics import usage_stats as usage_service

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
        was_active = self._snapshot_active
        self._snapshot_active = active
        # Hidden windows retain live state for reopening, at a lower refresh rate.
        self._delta_timer.setInterval(50 if active else 250)
        if active:
            self._flush_runtime_deltas()
            if not was_active and self._snapshot_pending and not self._snapshot_timer.isActive():
                self._snapshot_timer.start()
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
            event_type in {"agent.runtime.delta", "agent.runtime.reasoning"}
            and isinstance(payload, dict)
            and payload.get("sessionId")
            and isinstance(payload.get("text"), str)
        ):
            # Coalesce adjacent chunks of the same turn. Never cross a control,
            # reset, persisted-message or terminal event, or another session.
            previous = self._pending_deltas[-1] if self._pending_deltas else None
            if (
                previous
                and previous.get("type") == event_type
                and all(
                    previous["payload"].get(key) == payload.get(key)
                    for key in ("sessionId", "turnId", "round")
                )
            ):
                previous["payload"]["text"] += payload["text"]
            else:
                self._pending_deltas.append(event)
            if not self._delta_timer.isActive():
                self._delta_timer.start()
            return
        self._flush_runtime_deltas()
        self.agentEvent.emit(event_json)
        if event_type in {
            "agent.tool.updated", "agent.tool.output", "agent.job.updated",
            "agent.artifact.updated", "agent.thought.updated", "agent.widget.updated",
        }:
            return  # The selected execution panel consumes this bounded update.
        if event_type == "agent.runtime.interaction":
            interaction = (event.get("payload") or {}).get("interaction") or {}
            if interaction.get("type") in {"tool_call", "model_fallback"}:
                return  # Live progress, not a structural session change.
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
        with self._settings_lock:
            self._settings_closed = True
            self._settings_pending = None
        self._snapshot_timer.stop()
        self._delta_timer.stop()
        self._pending_deltas.clear()
        self._snapshot_active = False
        self._snapshot_pending = False
        for attribute in ("_unsubscribe_sessions", "_unsubscribe_tasks", "_unsubscribe_knowledge", "_unsubscribe_models"):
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
        if detail.get("session", {}).get("kind") == "chat":
            from personai.agent.compaction_store import latest_summary
            detail["compactionSummary"] = latest_summary(session_id)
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

    @Slot(str, str, str, str, result=str)
    def openArtifact(self, session_id: str, artifact_id: str, mode: str, request_id: str) -> str:
        """Reveal or open one delivered file on the local desktop."""
        return self._artifact_job(
            session_id,
            artifact_id,
            request_id,
            lambda sid, aid: self._harness.open_artifact(sid, aid, mode=mode),
        )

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

    @Slot(str, str, int, result=str)
    def turnFileChanges(self, session_id: str, turn_id: str, file_id: int) -> str:
        from personai.agent.file_changes import review
        return self._json(review(session_id, turn_id, file_id))

    @Slot(str, str, result=str)
    def undoTurnFiles(self, session_id: str, turn_id: str) -> str:
        from personai.agent.file_changes import undo
        return self._json(undo(session_id, turn_id))

    @Slot(str, str, result=str)
    def turnDiagnostics(self, session_id: str, turn_id: str) -> str:
        from personai.agent.diagnostics import turn_diagnostics
        try:
            return self._json(turn_diagnostics(session_id, turn_id))
        except Exception:
            return self._json(None)

    @Slot(str, str, result=str)
    def exportTurnDiagnostics(self, session_id: str, turn_id: str) -> str:
        from PySide6.QtWidgets import QFileDialog
        from personai.agent.diagnostics import turn_diagnostics
        from personai.common.storage import atomic_write_json
        try:
            data = turn_diagnostics(session_id, turn_id)
            if data is None:
                return self._json(dict(ok=False, error="执行记录不存在"))
            path, _ = QFileDialog.getSaveFileName(
                self._dialog_parent(), "导出耗时诊断", "personai-diagnostics.json", "JSON (*.json)")
            if not path:
                return self._json(dict(ok=False, cancelled=True))
            atomic_write_json(path, data)
            return self._json(dict(ok=True))
        except Exception:
            return self._json(dict(ok=False, error="诊断导出失败，请重试"))

    @Slot(str, str, result=str)
    def stopCommandJob(self, session_id: str, job_id: str) -> str:
        return self._json(self._harness.stop_command_job(session_id, job_id))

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

    @Slot(str, str, result=str)
    def renameSession(self, session_id: str, title: str) -> str:
        try:
            ok = self._harness.rename(str(session_id or "").strip(), str(title or ""))
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return self._json({"ok": bool(ok), "error": error, "snapshot": self._snapshot()})

    @Slot(str, bool, result=str)
    def archiveSession(self, session_id: str, archived: bool) -> str:
        try:
            ok = self._harness.set_archived(str(session_id or "").strip(), bool(archived))
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return self._json({"ok": bool(ok), "error": error, "snapshot": self._snapshot()})

    @Slot(str, result=str)
    def openWorkspaceFolder(self, path: str) -> str:
        from pathlib import Path
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from personai.workspace import workspaces as ws_store

        try:
            target = Path(str(path or "").strip()).expanduser().resolve()
            allowed = {Path(w["path"]).resolve() for w in ws_store.list_workspaces() if w.get("path")}
            active_dir = ws_store.active_watch_dir()
            if active_dir:
                allowed.add(Path(active_dir).resolve())
            if target not in allowed or not target.is_dir():
                return self._json({"ok": False, "error": "工作区目录不存在或未授权"})
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
            return self._json({"ok": bool(opened), "error": "" if opened else "无法打开文件夹"})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "error": str(exc)})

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
                exclude_conversation_channel='pet',
            )
        )

    @Slot(str, result=str)
    def cancelSession(self, session_id: str) -> str:
        result = self._harness.cancel(session_id)
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, result=str)
    def retrySession(self, session_id: str, turn_id: str, client_submit_id: str) -> str:
        result = self._harness.send(session_id, command_type="retry_turn",
                                    content=turn_id, client_submit_id=client_submit_id)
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

    @Slot(str, str, str, bool, str, result=str)
    def messageImage(self, session_id: str, message_id: str, attachment_id: str,
                     thumbnail: bool, request_id: str) -> str:
        if not request_id or len(request_id) > 100 or not _message_image_gate.acquire(blocking=False):
            return self._json({"ok": False, "error": "图片读取繁忙，请重试"})
        def work():
            try:
                from personai.attachments.store import message_image
                result = message_image(session_id, message_id, attachment_id, thumbnail=thumbnail)
            except Exception:
                result = {"ok": False, "error": "图片读取失败，请重试"}
            finally:
                _message_image_gate.release()
            try:
                self.messageImageLoaded.emit(self._json({"requestId": request_id, **result}))
            except RuntimeError:
                pass
        try:
            threading.Thread(target=work, name="message-image", daemon=True).start()
        except Exception:
            _message_image_gate.release()
            return self._json({"ok": False, "error": "图片读取失败，请重试"})
        return self._json({"ok": True})

    @Slot(str, result=str)
    def uploadImage(self, data_url: str) -> str:
        """Admit one pasted image and return its durable reference.

        The frontend downscales before calling this: a multi-megabyte base64
        string would otherwise cross the WebChannel as one JSON payload.
        """
        from personai.attachments import store as attachment_store

        try:
            payload, media_type = attachment_store.decode_data_url(data_url)
            ref = attachment_store.admit(payload, declared_media_type=media_type)
            return self._json({"ok": True, "attachment": ref.to_json()})
        except attachment_store.AttachmentError as exc:
            return self._json({"ok": False, "error": str(exc), "code": exc.code})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "error": f"图片处理失败：{exc}"})

    @Slot(str, str, str, str, result=str)
    def continueSessionWithAttachments(
        self,
        session_id: str,
        content: str,
        client_submit_id: str,
        attachments_json: str,
    ) -> str:
        try:
            refs = self._attachment_refs(attachments_json)
        except (TypeError, ValueError) as exc:
            result = {"ok": False, "reason": "invalid_attachments", "error": str(exc)}
        else:
            result = self._harness.send(
                session_id,
                content=content,
                client_submit_id=client_submit_id,
                attachments=refs or None,
            )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @staticmethod
    def _attachment_refs(payload: str) -> list:
        """Parse the attachment list the frontend keeps after ``uploadImage``."""
        import json as _json

        from personai.attachments import store as attachment_store

        try:
            parsed = _json.loads(payload or "[]")
        except (TypeError, ValueError) as exc:
            raise ValueError("图片引用无效") from exc
        if not isinstance(parsed, list) or len(parsed) > 8:
            raise ValueError("图片引用无效或数量超过上限")
        refs = attachment_store.refs_from_json(parsed)
        if len(refs) != len(parsed):
            raise ValueError("图片引用无效")
        return refs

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

    @Slot(str, str, str, str, str, result=str)
    def continueSessionWithAttachmentsDelivery(
        self,
        session_id: str,
        content: str,
        client_submit_id: str,
        attachments_json: str,
        delivery: str,
    ) -> str:
        try:
            refs = self._attachment_refs(attachments_json)
        except (TypeError, ValueError) as exc:
            result = {"ok": False, "reason": "invalid_attachments", "error": str(exc)}
        else:
            result = self._harness.send(
                session_id,
                content=content,
                client_submit_id=client_submit_id,
                attachments=refs or None,
                delivery="steer" if str(delivery or "").strip().lower() == "steer" else "queue",
            )
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, str, str, result=str)
    def updateQueuedInstruction(
        self,
        session_id: str,
        command_id: str,
        action: str,
        content: str,
    ) -> str:
        result = self._harness.update_queue(
            session_id,
            command_id,
            action=action,
            content=content,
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
    def reworkRequest(self, session_id: str, note: str) -> str:
        """Preview the follow-up delegation without creating anything."""
        return self._json(self._harness.rework_request(session_id, note=note))

    @Slot(str, str, result=str)
    def createReworkTask(self, session_id: str, note: str) -> str:
        """Create a follow-up delegation in the inbox; the user starts it."""
        request = self._harness.rework_request(session_id, note=note)
        if not request.get("ok") or self._manager is None:
            return self._json({"result": request, "snapshot": self._snapshot()})
        task = self._manager.create_canvas_task(request["title"], request["desc"],
            **({'plan_first': True} if request.get('planFirst') else {}),
            **({"task_contract": request["taskContract"]} if request.get("taskContract") else {}))
        task_id = str(task.get("id") or "")
        result = {**request, "reason": "rework_task_created", "taskId": task_id}
        return self._json({"result": result, "snapshot": self._snapshot()})

    @Slot(str, str, result=str)
    def createTask(self, title: str, desc: str) -> str:
        if self._manager is not None:
            self._manager.create_canvas_task(title, desc)
        return self.snapshot()

    @Slot(str, result=str)
    def sendChat(self, text: str) -> str:
        """新建一个「对话」会话（kind=chat）并立刻发出第一句。

        和「发起委托」分开：不建任务契约、不进委托箱、不要求验收。
        用户只想要一个能直接说话的会话时，不必填任何表单。
        """
        return self.sendChatWithPolicy(text, '', 'read-only')

    @Slot(str, str, str, result=str)
    def sendChatWithPolicy(self, text: str, root: str, preset: str) -> str:
        return self.sendChatWithPolicyAttachments(text, root, preset, '[]')

    @Slot(str, str, str, str, result=str)
    def sendChatWithPolicyAttachments(
        self, text: str, root: str, preset: str, attachments_json: str,
    ) -> str:
        return self.sendChatWithOptions(text, root, preset, attachments_json, 'default')

    @Slot(str, str, str, str, str, result=str)
    def sendChatWithOptions(self, text: str, root: str, preset: str, attachments_json: str, effort: str) -> str:
        from personai.agent.harness import normalize_conversation_input
        try:
            refs = self._attachment_refs(attachments_json)
            content = normalize_conversation_input(text, has_attachments=bool(refs))
            started = self._harness.start_conversation(content, channel='desktop',
                workspace_root=root, permission_preset=preset, attachments=refs or None, reasoning_effort=effort)
            result = {'ok': True, 'taskId': str(started.get('sessionId') or '')}
        except (ValueError, RuntimeError) as exc:
            result = {'ok': False, 'error': str(exc)}
        return self._json({'result': result, 'snapshot': self._snapshot()})

    @Slot(str, result=str)
    def sessionPermissions(self, session_id: str) -> str:
        from personai.agent import file_permissions
        try:
            return self._json({'ok': True, 'policy': file_permissions.ensure(session_id)})
        except Exception as exc:
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(str, str, str, int, result=str)
    def setSessionPermissions(self, session_id: str, preset: str, approval: str, revision: int) -> str:
        from personai.agent import file_permissions
        try:
            policy = file_permissions.set_policy(session_id, preset=preset, approval=approval, revision=revision)
            return self._json({'ok': True, 'policy': policy})
        except Exception as exc:
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(str, str, int, result=str)
    def setSessionWorkspace(self, session_id: str, path: str, revision: int) -> str:
        from personai.agent import file_permissions
        from personai.workspace import workspaces
        try:
            policy = file_permissions.set_workspace(session_id, path, revision=revision)
            try:
                workspaces.ensure_workspace(policy['root'], activate=True)
                event_bus.publish('admin.settings_changed', {'section': 'projects'}, source='desktop')
            except Exception as exc:  # noqa: BLE001
                _log.warning('切换会话工作区后登记工作空间失败（%s）', type(exc).__name__)
            return self._json({
                'ok': True,
                'policy': policy,
                'workspace': workspace_info_payload(selected_root=policy['root']),
            })
        except Exception as exc:  # noqa: BLE001
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(str, result=str)
    def slashCommands(self, name: str) -> str:
        from personai.config import get_personai_dir
        from personai.workspace.slash_commands import slash_commands

        return self._json(slash_commands(get_personai_dir(), name))

    @Slot(str, str, result=str)
    def workspaceFiles(self, root: str, query: str) -> str:
        from personai.workspace.file_index import list_workspace_files

        target_root = str(root or "").strip()
        if not target_root:
            target_root = str(workspace_info_payload().get("root") or "")
        return self._json(list_workspace_files(target_root, query, limit=30))

    @Slot(str, str, str, result=str)
    def compactSession(self, session_id: str, focus: str, request_id: str) -> str:
        """在后台线程执行 /compact 手动上下文压缩，结果通过 compactionFinished 带 requestId 返回。"""
        if not session_id.strip():
            return self._json({'ok': False, 'error': '当前没有可压缩的会话。'})
        if not request_id or len(request_id) > 100 or not _compaction_gate.acquire(blocking=False):
            return self._json({'ok': False, 'error': '已有上下文压缩正在进行，请稍候。'})

        def work():
            try:
                from personai.agent.compaction import compact_session_manually

                def complete(messages, **options):
                    return get_agent_host().model_service().complete_chat_result(messages, **options)

                result = compact_session_manually(session_id.strip(), focus=focus, complete=complete)
            except Exception as exc:  # noqa: BLE001
                _log.warning('手动上下文压缩失败（%s）', type(exc).__name__)
                result = {'ok': False, 'error': str(exc) if isinstance(exc, ValueError) else '上下文压缩失败，请稍后重试。'}
            finally:
                _compaction_gate.release()
            try:
                self.compactionFinished.emit(self._json({'requestId': request_id, **result}))
            except RuntimeError:
                pass

        try:
            threading.Thread(target=work, name='session-compaction', daemon=True).start()
        except Exception:  # noqa: BLE001
            _compaction_gate.release()
            return self._json({'ok': False, 'error': '无法启动上下文压缩任务，请稍后重试。'})
        return self._json({'ok': True})

    @Slot(str, result=str)
    def setDefaultPermissionPreset(self, preset: str) -> str:
        """持久化新对话的默认权限预设（走后台同一套校验与广播路径）。"""
        try:
            from personai.admin import config as admin_config
            current = admin_config.snapshot('execution')
            values = dict(current['values'])
            values['tools.defaultPermissionPreset'] = str(preset or '').strip()
            admin_config.save('execution', current['revision'], values)
            return self._json(workspace_info_payload())
        except Exception as exc:  # noqa: BLE001
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(result=str)
    def workspaceInfo(self) -> str:
        """新会话的默认工作区与部署能力。

        已有会话的目录和权限由 sessionPermissions 返回，不从全局设置推断。
        """
        try:
            return self._json(workspace_info_payload())
        except Exception as exc:  # noqa: BLE001
            return self._json({'ok': False, 'error': str(exc)})

    def _dialog_parent(self):
        from PySide6.QtWidgets import QWidget
        return self._window if isinstance(self._window, QWidget) else None

    @Slot(result=str)
    def chooseWorkspace(self) -> str:
        """选择新会话的工作区目录，并自动登记为常用工作空间。

        已有会话继续使用创建时固定的目录；选择动作不修改已有会话权限。
        """
        from PySide6.QtWidgets import QFileDialog

        # The configured root only preselects a folder; reading it must not block choosing one.
        try:
            from personai.admin import config as admin_config
            start = str(admin_config.snapshot('execution')['values'].get('tools.workspaceRoot') or '').strip()
        except Exception as exc:  # noqa: BLE001
            _log.warning('读取默认工作区失败，从主目录打开（%s）', type(exc).__name__)
            start = ''
        path = QFileDialog.getExistingDirectory(
            self._dialog_parent(), '选择工作空间目录', start or str(Path.home()),
        )
        if not path:
            return self._json({'ok': False, 'cancelled': True})
        return self.selectWorkspace(path)

    @Slot(str, result=str)
    def selectWorkspace(self, path: str) -> str:
        """切换到指定本地目录作为新会话工作区，并记入常用工作空间列表。"""
        try:
            from personai.common import event_bus
            from personai.tools.policy import validate_workspace_root
            from personai.workspace import workspaces

            selected, reason = validate_workspace_root(path)
            if selected is None:
                raise ValueError(reason)
            try:
                workspaces.ensure_workspace(str(selected), activate=True)
                event_bus.publish('admin.settings_changed', {'section': 'projects'}, source='desktop')
            except Exception as exc:  # noqa: BLE001
                _log.warning('登记工作空间失败（%s），仍允许当前草稿使用该目录', type(exc).__name__)
            return self._json(workspace_info_payload(selected_root=str(selected)))
        except Exception as exc:  # noqa: BLE001
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(str, str, result=str)
    def createWorkspace(self, name: str, parent_dir: str = '') -> str:
        """新建本地工作空间文件夹并切换过去。"""
        try:
            from personai.common import event_bus
            from personai.tools.policy import validate_workspace_root
            from personai.workspace import workspaces

            entry = workspaces.create_workspace(
                name,
                parent_dir or None,
                activate=True,
                validator=validate_workspace_root,
            )
            event_bus.publish('admin.settings_changed', {'section': 'projects'}, source='desktop')
            return self._json(workspace_info_payload(selected_root=entry['path']))
        except Exception as exc:  # noqa: BLE001
            return self._json({'ok': False, 'error': str(exc)})

    @Slot(result=str)
    def pickWorkspaceParent(self) -> str:
        """选择新建工作空间的存放父目录。"""
        from PySide6.QtWidgets import QFileDialog
        from personai.workspace import workspaces

        default_parent = workspaces.default_workspaces_root()
        start = str(default_parent) if default_parent.is_dir() else str(Path.home())
        path = QFileDialog.getExistingDirectory(self._dialog_parent(), '选择新建工作空间的存放目录', start)
        if not path:
            return self._json({'ok': False, 'cancelled': True})
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            return self._json({'ok': False, 'error': f'目录不存在：{resolved}'})
        return self._json({'ok': True, 'path': str(resolved)})

    @Slot(str, str, str, result=str)
    @Slot(str, str, str, str, str, str, result=str)
    def createConfirmedTask(self, title: str, desc: str, contract_json: str, runtime_kind: str = 'chat_api', workspace_root: str = '', file_preset: str = 'read-only') -> str:
        """Validate before creating anything. This does not start execution or grant permissions."""
        try:
            from personai.agent.contract import normalize_contract
            contract = normalize_contract(json.loads(contract_json))
            if not (title.strip() or desc.strip()):
                raise ValueError("请填写任务目标")
            if self._manager is None:
                raise ValueError("桌宠空间尚未就绪")
            task = self._manager.create_canvas_task(title, desc, task_contract=contract,
                runtime_kind=runtime_kind, workspace_root=workspace_root, file_preset=file_preset)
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
    @Slot(str, str, str, str, str, str, result=str)
    def createPlannedTask(self, title: str, desc: str, contract_json: str, runtime_kind: str = 'chat_api', workspace_root: str = '', file_preset: str = 'read-only') -> str:
        from personai.agent.contract import normalize_contract
        try:
            contract = normalize_contract(json.loads(contract_json))
            if not (title.strip() or desc.strip()) or len(title + desc) > 15998:
                raise ValueError('请填写任务目标，标题和内容合计不超过 15998 字')
            if self._manager is None:
                raise ValueError('桌宠空间尚未就绪')
            task = self._manager.create_canvas_task(title, desc, task_contract=contract, plan_first=True,
                runtime_kind=runtime_kind, workspace_root=workspace_root, file_preset=file_preset)
            result = {'ok': True, 'taskId': task['id']}
        except (ValueError, TypeError) as exc:
            result = {'ok': False, 'error': str(exc)}
        return self._json({'result': result, 'snapshot': self._snapshot()})

    @Slot(str, int, str, str, result=str)
    def reviewTaskPlan(self, task_id: str, revision: int, action: str, feedback: str) -> str:
        from personai.agent import planning as task_planning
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
        from personai.workspace import task_service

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

    @Slot(result=str)
    def scheduledJobs(self) -> str:
        from personai.workspace import scheduled_tasks

        try:
            return self._json({"ok": True, "jobs": scheduled_tasks.list_enriched_jobs()})
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "jobs": [], "error": str(exc)})

    @Slot(str, result=str)
    def saveScheduledJob(self, draft_json: str) -> str:
        from personai.workspace import scheduled_tasks

        try:
            draft = json.loads(draft_json) if draft_json else {}
        except json.JSONDecodeError:
            return self._json({"ok": False, "jobs": [], "error": "无效的定时委托参数"})
        if not isinstance(draft, dict) or not str(draft.get("name") or "").strip():
            return self._json(
                {
                    "ok": False,
                    "jobs": scheduled_tasks.list_enriched_jobs(seed_if_missing=False),
                    "error": "请填写定时委托名称",
                }
            )
        saved = scheduled_tasks.upsert_job(draft)
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if saved is None:
            return self._json({"ok": False, "jobs": jobs, "error": "保存定时委托失败"})
        enriched = next((item for item in jobs if item.get("id") == saved.get("id")), saved)
        return self._json({"ok": True, "job": enriched, "jobs": jobs})

    @Slot(str, bool, result=str)
    def toggleScheduledJob(self, job_id: str, enabled: bool) -> str:
        from personai.workspace import scheduled_tasks

        updated = scheduled_tasks.set_job_enabled(job_id, bool(enabled))
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if updated is None:
            return self._json({"ok": False, "jobs": jobs, "error": "未找到该定时委托"})
        return self._json({"ok": True, "jobs": jobs})

    @Slot(str, result=str)
    def removeScheduledJob(self, job_id: str) -> str:
        from personai.workspace import scheduled_tasks

        removed = scheduled_tasks.remove_job(job_id)
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if not removed:
            return self._json({"ok": False, "jobs": jobs, "error": "未找到该定时委托"})
        return self._json({"ok": True, "jobs": jobs})

    @Slot(str, result=str)
    def runScheduledJobNow(self, job_id: str) -> str:
        from personai.services.scheduled_job_runner import run_scheduled_job_now

        reply = run_scheduled_job_now(job_id, coordinator=self._manager)
        if reply.get("kind") == "task":
            reply["snapshot"] = self._snapshot()
        return self._json(reply)

    @Slot(result=str)
    def companionLife(self) -> str:
        from personai.services import companion_life

        try:
            return self._json(companion_life.companion_life_snapshot())
        except Exception as exc:  # noqa: BLE001
            return self._json({"ok": False, "error": str(exc)})

    @Slot(result=str)
    def triggerBiliSurfNow(self) -> str:
        from personai.services import companion_life

        reply = companion_life.trigger_bili_surf_now(coordinator=self._manager)
        if reply.get("taskId") or reply.get("sessionId"):
            reply["snapshot"] = self._snapshot()
        return self._json(reply)

    @Slot(int, result=str)
    def enableAutoBiliSurf(self, every_minutes: int) -> str:
        from personai.services import companion_life

        return self._json(companion_life.enable_auto_bili_surf(every_minutes=every_minutes))

    @Slot(str, str, result=str)
    def actCompanionComment(self, comment_id: str, action: str) -> str:
        from personai.services import companion_life

        return self._json(companion_life.act_companion_comment(comment_id, action))

    @Slot(str, result=str)
    def deleteCompanionObservation(self, obs_id: str) -> str:
        from personai.services import companion_life

        return self._json(companion_life.delete_companion_observation(obs_id))

    @Slot(result=str)
    def writeCompanionDiaryNow(self) -> str:
        from personai.services import companion_life

        return self._json(companion_life.write_companion_diary_now(background=True))

    @Slot(str, result=str)
    def companionStoryboard(self, bvid: str) -> str:
        from personai.services import companion_life

        return self._json(companion_life.companion_storyboard(bvid))

    @Slot(str, result=str)
    def saveCompanionLifeSettings(self, settings_json: str) -> str:
        from personai.services import companion_life

        try:
            payload = json.loads(settings_json) if settings_json else {}
        except json.JSONDecodeError:
            return self._json({"ok": False, "error": "无效的设置参数"})
        return self._json(companion_life.save_companion_life_settings(payload if isinstance(payload, dict) else {}))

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


class _TaskWebView(QWebEngineView):
    """Keep native text editing without exposing browser navigation commands."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        event.accept()
        request = self.lastContextMenuRequest()
        if request is None:
            return
        request.setAccepted(True)
        flags = request.editFlags()
        flag = QWebEngineContextMenuRequest.EditFlag
        action = QWebEnginePage.WebAction
        shortcut = QKeySequence.StandardKey
        menu = QMenu(self)
        menu.setObjectName("taskTextContextMenu")

        def add(label, web_action, enabled, key=None):
            item = menu.addAction(label)
            item.setEnabled(bool(enabled))
            if key is not None:
                item.setShortcut(QKeySequence(key))
            item.triggered.connect(
                lambda checked=False, command=web_action: self.page().triggerAction(command)
            )

        if request.isContentEditable():
            if flags & (flag.CanUndo | flag.CanRedo):
                add("撤销", action.Undo, flags & flag.CanUndo, shortcut.Undo)
                add("重做", action.Redo, flags & flag.CanRedo, shortcut.Redo)
                menu.addSeparator()
            add("剪切", action.Cut, flags & flag.CanCut, shortcut.Cut)
            add("复制", action.Copy, flags & flag.CanCopy, shortcut.Copy)
            add("粘贴", action.PasteAndMatchStyle, flags & flag.CanPaste, shortcut.Paste)
            menu.addSeparator()
            add("全选", action.SelectAll, flags & flag.CanSelectAll, shortcut.SelectAll)
        elif request.selectedText() and flags & flag.CanCopy:
            add("复制", action.Copy, True, shortcut.Copy)
        if request.linkUrl().isValid() and not request.linkUrl().isEmpty():
            if menu.actions():
                menu.addSeparator()
            add("复制链接", action.CopyLinkToClipboard, True)
        if not menu.actions():
            menu.deleteLater()
            return
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(event.globalPos())


class TaskCanvasWindow(QDialog):
    """Web 桌宠空间窗口。"""

    admin_requested = Signal(str)

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._workspace_page = ""
        # A close only hides this cached workspace. Teardown is explicit at exit.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        if parent is None:
            flags = (self.windowFlags() & ~Qt.WindowType.WindowType_Mask) | (
                Qt.WindowType.Window
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowSystemMenuHint
                | Qt.WindowType.WindowMinimizeButtonHint
                | Qt.WindowType.WindowMaximizeButtonHint
                | Qt.WindowType.WindowCloseButtonHint
            )
            flags &= ~Qt.WindowType.WindowStaysOnTopHint
            self.setWindowFlags(flags)
        self.setWindowTitle("桌宠空间")
        self.resize(1180, 760)
        self.setMinimumSize(960, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._content_stack = QStackedWidget(self)
        root.addWidget(self._content_stack, 1)
        self.view = _TaskWebView(self)
        # The packaged file:// workspace embeds settings from the local HTTP API.
        self.view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True,
        )
        self._content_stack.addWidget(self.view)
        self.setFocusProxy(self.view)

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

    def show_settings(self, page_key: str = "general") -> None:
        if self.view is None:
            return
        target = f"settings:{str(page_key or 'general').strip() or 'general'}"
        self._content_stack.setCurrentWidget(self.view)
        self._workspace_page = target
        if self.isVisible():
            self.view.setFocus()
        if self.bridge is not None:
            self.bridge.workspaceNavigation.emit(target)
            self.bridge.set_snapshot_active(self.isVisible())

    def show_workspace(self, page_key: str = "") -> None:
        if self.view is None:
            return
        if page_key and page_key not in {"dashboard", "workspace", "life", "tasks", "archive"}:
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
        if self.view is not None and self._content_stack.currentWidget() is self.view:
            self.view.setFocus()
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
