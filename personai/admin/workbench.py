"""Qt-free workbench coordinator and action service shared by Web and Desktop."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from personai.agent.harness import HarnessController, HarnessRuntime, HarnessSpec
from personai.agent.host import get_agent_host
from personai.agent.runtime import RuntimeEvents, RuntimeLaunchError
from personai.common import event_bus
from personai.common.log import get_logger
from personai.desktop import theme_presets
from personai.memory import decision_cards
from personai.prompts import protocols as prompt_protocols
from personai.prompts.assistant_identity import (
    ASSISTANT_ID,
    ASSISTANT_TARGET_ID,
    assistant_identity,
)
from personai.workspace import member_profiles
from personai.workspace import members as members_store
from personai.workspace import task_service

_log = get_logger("workbench")

_artifact_gate = threading.BoundedSemaphore(1)
_balance_gate = threading.BoundedSemaphore(1)
_message_image_gate = threading.BoundedSemaphore(2)
_compaction_gate = threading.BoundedSemaphore(1)

ADMIN_PAGES = {
    "overview": "settings",
    "coding": "general",
    "models": "settings",
    "settings": "settings",
    "memory": "memories",
    "memories": "memories",
    "embedding": "vector-model",
    "vector": "vector-model",
    "vector-model": "vector-model",
    "pet": "appearance",
    "workspace": "general",
    "system": "diagnostics",
    "workspaces": "general",
    "projects": "general",
    "approval-rules": "execution",
    "deliveries": "execution",
    "capabilities": "diagnostics",
    "permissions": "diagnostics",
    "packs": "skills",
    **{
        key: key
        for key in (
            "general",
            "archived-sessions",
            "logs",
            "usage",
            "vision",
            "speech",
            "appearance",
            "soul",
            "recall",
            "skills",
            "plugins",
            "data",
            "diagnostics",
            "behavior",
            "privacy",
            "execution",
            "memory-behavior",
            "conversation-memory",
            "workspace-instructions",
        )
    },
}


def resolve_admin_page(page: str) -> Optional[str]:
    """Resolve a requested admin page id without importing PySide6."""
    if page in ADMIN_PAGES:
        return ADMIN_PAGES[page]
    from personai.plugins import official, package_hooks

    declared = package_hooks.page(page)
    if declared is not None and official.is_available(declared.owner):
        return declared.id
    if page and page.startswith("community-"):
        from personai.plugins.manager import get_plugin_manager
        from personai.plugins.package import PluginError
        try:
            if any(item["id"] == page for item in get_plugin_manager().admin_pages()):
                return page
        except PluginError:
            pass
    return None


def _member_ids(values: Optional[Iterable[object]]) -> list[str]:
    out: list[str] = []
    for value in values or []:
        member_id = str(value or "").strip()
        if member_id and member_id not in out:
            out.append(member_id)
    return out


def workspace_items() -> list[dict]:
    from personai.workspace import workspaces

    items = []
    for entry in workspaces.list_workspaces():
        raw_path = str(entry.get("path") or "").strip()
        if not raw_path:
            continue
        items.append(
            {
                "id": str(entry.get("id") or raw_path),
                "name": str(entry.get("name") or Path(raw_path).name or raw_path),
                "path": raw_path,
                "exists": Path(raw_path).is_dir(),
                "isActive": bool(entry.get("is_active")),
            }
        )
    return items


def workspace_info_payload(selected_root: str = "") -> dict:
    """Default workspace, registered workspace list, and permission presets."""
    from personai.agent.file_permissions import default_ui_preset, full_access_enabled
    from personai.tools.policy import load_tools_config, validate_workspace_root
    from personai.workspace import workspaces

    root = str(selected_root or "").strip()
    if not root:
        active = workspaces.get_active()
        if active and active.get("path"):
            resolved, _ = validate_workspace_root(str(active["path"]))
            if resolved is not None:
                root = str(resolved)
    if not root:
        cfg = load_tools_config()
        root = str(cfg.workspace_root)
    return {
        "ok": True,
        "root": root,
        "name": Path(root).name or root,
        "readScope": "workspace",
        "fullAccessAvailable": full_access_enabled(),
        "defaultPreset": default_ui_preset(),
        "workspaces": workspace_items(),
        "defaultParent": str(workspaces.default_workspaces_root()),
    }


def apply_workspace_root(path: str) -> dict:
    from personai.admin import config as admin_config
    from personai.workspace import workspaces

    current = admin_config.snapshot("execution")
    values = dict(current["values"])
    values["tools.workspaceRoot"] = str(path)
    admin_config.save("execution", current["revision"], values)
    try:
        workspaces.ensure_workspace(str(path), activate=True)
    except Exception:  # noqa: BLE001
        pass
    return workspace_info_payload(selected_root=str(Path(path).expanduser().resolve()))


def parse_attachment_refs(payload: object) -> list:
    from personai.attachments import store as attachment_store

    if isinstance(payload, str):
        try:
            parsed = json.loads(payload or "[]")
        except (TypeError, ValueError) as exc:
            raise ValueError("图片引用无效") from exc
    elif payload is None:
        parsed = []
    else:
        parsed = payload
    if not isinstance(parsed, list) or len(parsed) > 8:
        raise ValueError("图片引用无效或数量超过上限")
    refs = attachment_store.refs_from_json(parsed)
    if len(refs) != len(parsed):
        raise ValueError("图片引用无效")
    return refs


class _HeadlessTaskRun:
    """Thread-safe headless task execution bridge without QObject/Signal."""

    def __init__(
        self,
        member: dict,
        on_done: Callable[[str], None],
        on_error: Callable[[str], None],
        on_finished_cb: Callable[["_HeadlessTaskRun"], None],
    ) -> None:
        self._member = dict(member)
        self.participant_ids = {str(member.get("id") or "")}
        self._on_done = on_done
        self._on_error = on_error
        self._on_finished_cb = on_finished_cb
        self._host = get_agent_host()
        self._harness = HarnessRuntime(controller=HarnessController(host=self._host))
        self._session_id = ""
        self._did_finish = False
        self._lock = threading.Lock()

    def start(self, task: dict) -> None:
        member = self._member
        if member.get("id") == ASSISTANT_ID:
            from personai.agent import planning as task_planning

            plan = task.get("planReview")
            title = str(task.get("title") or "").strip()
            description = str(task.get("desc") or "").strip()
            content = title + (("\n\n" + description) if description else "")
            try:
                result = self._harness.start(
                    HarnessSpec(
                        objective=content or "未命名任务",
                        title=title,
                        workspace_id=str(task.get("id") or ""),
                        task_contract=task.get("taskContract"),
                        approved_plan=task_planning.approved_snapshot(task) if plan else None,
                        runtime_kind=str(task.get("runtimeKind") or "chat_api"),
                        approval_available=task.get("approvalAvailable", True) is True,
                        task_origin=str(task.get("origin") or "unknown"),
                        file_policy={
                            "root": str(task.get("workspaceRoot") or ""),
                            "preset": str(task.get("filePreset") or "read-only"),
                        },
                    ),
                    runtime_events=RuntimeEvents(
                        on_message=self._handle_done,
                        on_error=self._handle_error,
                        on_finished=self._handle_finished,
                    ),
                )
                self._session_id = str(result.get("sessionId") or "")
                if plan:
                    task_planning.record_launch(task["id"], plan["revision"], self._session_id)
            except RuntimeLaunchError as exc:
                if plan:
                    task_planning.record_launch(
                        task["id"], plan["revision"], exc.session_id, failed=True
                    )
                return
            except Exception as exc:  # noqa: BLE001
                if plan:
                    task_planning.record_launch(task["id"], plan["revision"], failed=True)
                self._handle_error(str(exc))
            return

        name = str(member.get("name") or "")
        work_profile = member_profiles.member_work_prompt(
            member,
            fallback="按目标和约束独立完成分配的工作",
        )
        title = str(task.get("title") or "").strip()
        description = str(task.get("desc") or "").strip()
        content = (title + (("\n\n" + description) if description else "")) or "未命名任务"
        system = prompt_protocols.build_worker_prompt(
            session_kind="task",
            agent_name=name,
            work_profile=work_profile,
            objective=content,
            peers="（单 Agent 执行）",
            assignment="独立完成用户交给主桌宠的当前委托，并返回可直接使用的结果。",
            output_contract="直接给出可用结果，不寒暄；必要时列出假设、风险和下一步。控制在 600 字以内。",
        )
        target = self._host.resolve_target_for_member(str(member.get("id") or ""))
        if target is None:
            self._handle_error("找不到这个能力帮手对应的 AgentTarget。")
            return
        try:
            result = self._harness.start(
                HarnessSpec(
                    objective=content,
                    target_id=target["id"],
                    system_prompt=system,
                    title=title,
                    workspace_id=str(task.get("id") or ""),
                    approval_available=task.get("approvalAvailable", True) is True,
                    task_origin=str(task.get("origin") or "unknown"),
                ),
                runtime_events=RuntimeEvents(
                    on_message=self._handle_done,
                    on_error=self._handle_error,
                    on_finished=self._handle_finished,
                ),
            )
            self._session_id = str(result.get("sessionId") or "")
        except RuntimeLaunchError:
            return
        except Exception as exc:  # noqa: BLE001
            self._handle_error(str(exc))

    def cancel(self) -> None:
        if self._session_id:
            self._harness.cancel(self._session_id)

    def _handle_done(self, full: str) -> None:
        self._on_done(full)
        self._finish()

    def _handle_error(self, message: str) -> None:
        self._on_error(message)
        self._finish()

    def _handle_finished(self, _status: str) -> None:
        self._finish()

    def _finish(self) -> None:
        with self._lock:
            if self._did_finish:
                return
            self._did_finish = True
        self._on_finished_cb(self)


class HeadlessTaskCoordinator:
    """Qt-free equivalent of WorkspaceManager for headless Web / server runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bridges: list[_HeadlessTaskRun] = []
        self._task_bridges: dict[str, _HeadlessTaskRun] = {}
        self._task_links: dict[str, list[str]] = {
            str(task.get("id") or ""): _member_ids(task.get("memberIds"))
            for task in task_service.list_tasks()
            if str(task.get("id") or "")
        }

    def create_canvas_task(
        self,
        title: str = "",
        desc: str = "",
        *,
        task_contract: Optional[dict] = None,
        plan_first: bool = False,
        runtime_kind: str = "chat_api",
        workspace_root: str = "",
        file_preset: str = "read-only",
    ) -> dict:
        task = task_service.create_task(
            title,
            desc,
            source="web",
            task_contract=task_contract,
            plan_first=plan_first,
            runtime_kind=runtime_kind,
            workspace_root=workspace_root,
            file_preset=file_preset,
        )
        with self._lock:
            self._task_links[task["id"]] = []
        return task

    def has_running_tasks(self) -> bool:
        with self._lock:
            return bool(self._task_bridges) or bool(get_agent_host().startup_continuation.task_sessions())

    def task_overview(self) -> list[dict]:
        task_service.sweep_legacy_scheduler_tasks()
        recovered_tasks = get_agent_host().startup_continuation.task_sessions()
        out: list[dict] = []
        assistant = assistant_identity()
        for task in task_service.list_tasks():
            if str(task.get("origin") or "") == "scheduler":
                continue
            task_id = str(task.get("id") or "")
            with self._lock:
                links = self._task_links.setdefault(task_id, _member_ids(task.get("memberIds")))
                valid_links = [
                    member_id for member_id in links if members_store.get_member(member_id) is not None
                ]
                if valid_links != links:
                    self._task_links[task_id] = valid_links
                    links = valid_links
                running = task_id in self._task_bridges or task_id in recovered_tasks
            item = dict(task)
            if "planReview" in task:
                from personai.agent.planning import view

                item["planReview"] = view(task)
            item["assistantId"] = ASSISTANT_ID
            item["assistantName"] = assistant["name"]
            item["running"] = running
            item["status"] = "running" if running else str(task.get("status") or "pending")
            item["linkedCount"] = len(links)
            item["linkedMembers"] = [
                {
                    "id": member_id,
                    "name": str((members_store.get_member(member_id) or {}).get("name") or "能力帮手"),
                    "tint": str((members_store.get_member(member_id) or {}).get("tint") or "#8cb4ff"),
                }
                for member_id in links
            ]
            out.append(item)
        return out

    def attach_member_to_task(self, member_id: str, task_id: str) -> bool:
        normalized_member_id = str(member_id or "").strip()
        normalized_task_id = str(task_id or "").strip()
        if members_store.get_member(normalized_member_id) is None:
            return False
        task = task_service.get_task(normalized_task_id)
        if task is None:
            return False
        with self._lock:
            links = self._task_links.setdefault(
                normalized_task_id, _member_ids(task.get("memberIds"))
            )
            if normalized_member_id in links:
                return False
            links.append(normalized_member_id)
            next_links = list(links)
        task_service.update_task(normalized_task_id, memberIds=next_links, source="web")
        return True

    def start_canvas_task(self, task_id: str) -> bool:
        return self._start_task(str(task_id or "").strip())

    def plan_canvas_task(self, task_id: str, revision: int, feedback: str = "") -> dict:
        from personai.agent import planning as task_planning
        from personai.services.model_access import get_model_service

        with self._lock:
            if task_id in self._task_bridges:
                raise ValueError("任务正在执行，不能重新规划")
        complete = task_planning.model_completion(get_model_service().complete_chat)
        return task_planning.request(task_id, revision, feedback, complete=complete)

    def approve_canvas_plan(self, task_id: str, revision: int) -> bool:
        from personai.agent import planning as task_planning

        with self._lock:
            if task_id in self._task_bridges:
                raise ValueError("任务已经启动")
        task_planning.approve(task_id, revision)
        return self._start_task(task_id, approved=True)

    def stop_canvas_task(self, task_id: str) -> bool:
        normalized_id = str(task_id or "").strip()
        with self._lock:
            bridge = self._task_bridges.get(normalized_id)
        if bridge is None:
            return get_agent_host().startup_continuation.stop_task(normalized_id)
        bridge.cancel()
        task_service.stop_task(normalized_id, reason="user_requested", source="web")
        return True

    def _start_task(self, task_id: str, *, approved: bool = False) -> bool:
        with self._lock:
            if not task_id or task_id in self._task_bridges or get_agent_host().startup_continuation.task_sessions().get(task_id):
                return False
        task = task_service.get_task(task_id)
        if task is None:
            return False
        if task.get("planReview") is not None and not approved:
            return False
        links = [ASSISTANT_ID]

        def on_done(text: str) -> None:
            task_service.complete_task(task_id, text, member_ids=links, source="web")

        def on_error(message: str) -> None:
            task_service.fail_task(task_id, message, member_ids=links, source="web")

        run = _HeadlessTaskRun(assistant_identity(), on_done, on_error, self._on_finished)
        with self._lock:
            if task_id in self._task_bridges:
                return False
            setattr(run, "_task_id", task_id)
            self._bridges.append(run)
            self._task_bridges[task_id] = run
        task_service.mark_running(task_id, member_ids=[ASSISTANT_ID], source="web")
        run.start(task)
        return True

    def _on_finished(self, run: _HeadlessTaskRun) -> None:
        with self._lock:
            if run in self._bridges:
                self._bridges.remove(run)
            task_id = str(getattr(run, "_task_id", "") or "")
            if task_id and self._task_bridges.get(task_id) is run:
                self._task_bridges.pop(task_id, None)

    def shutdown(self) -> None:
        with self._lock:
            runs = list(self._bridges)
            self._bridges.clear()
            self._task_bridges.clear()
            self._task_links.clear()
        for run in runs:
            run.cancel()


_coordinator_lock = threading.Lock()
_active_coordinator: Any = None


def set_workbench_coordinator(coordinator: Any) -> None:
    """Share the active desktop WorkspaceManager or headless coordinator with HTTP routes."""
    global _active_coordinator
    with _coordinator_lock:
        _active_coordinator = coordinator


def get_workbench_coordinator() -> Any:
    global _active_coordinator
    with _coordinator_lock:
        if _active_coordinator is None:
            _active_coordinator = HeadlessTaskCoordinator()
        return _active_coordinator


class WorkbenchService:
    """Synchronous workbench operations backing `/api/v1/workbench/*`."""

    def __init__(self, *, coordinator: Any = None, host: Any = None) -> None:
        self._coordinator = coordinator
        self._host = host
        self._harness = HarnessRuntime(
            controller=HarnessController(host=host) if host is not None else None
        )

    @property
    def coordinator(self) -> Any:
        return self._coordinator if self._coordinator is not None else get_workbench_coordinator()

    @property
    def host(self) -> Any:
        return self._host if self._host is not None else get_agent_host()

    def snapshot(self) -> dict[str, Any]:
        helpers = [dict(helper) for helper in members_store.list_members(seed_defaults=False)]
        tasks = self.coordinator.task_overview()
        try:
            agent_targets = [self.host.get_agent_target(ASSISTANT_TARGET_ID)]
        except Exception:  # noqa: BLE001
            agent_targets = []
        overview = self._harness.overview(recent_limit=60, exclude_conversation_channel="pet")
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

    def chat_models(self) -> dict[str, Any]:
        from personai.admin.store import chat_models_snapshot

        try:
            return {"ok": True, "selection": chat_models_snapshot()}
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "无法读取模型配置，请稍后重试。"}

    def select_chat_model(self, provider_id: str, revision: str) -> dict[str, Any]:
        from personai.admin.store import EditConflict, select_chat_model

        try:
            return {"ok": True, "selection": select_chat_model(provider_id, revision)}
        except ValueError as exc:
            payload = self.chat_models()
            payload.update(ok=False, error=str(exc), conflict=isinstance(exc, EditConflict))
            return payload
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "模型切换未完成，请重新读取配置后重试。"}

    def session_reasoning(self, session_id: str) -> dict:
        from personai.agent.model_preferences import read
        return read(session_id)

    def set_session_reasoning(self, session_id: str, effort: str, revision: int) -> dict:
        from personai.agent.model_preferences import save
        return save(session_id, effort, revision)

    def set_theme(self, preset_id: str, mode: str) -> dict[str, Any]:
        theme_presets.save_ui_theme(str(preset_id or ""), str(mode or ""))
        event_bus.publish("admin.settings_changed", {"section": "appearance"}, source="web")
        return self.snapshot()

    def remove_knowledge(self, card_id: str) -> dict[str, Any]:
        try:
            decision_cards.remove_card(str(card_id or ""))
        except Exception:  # noqa: BLE001
            pass
        return self.snapshot()

    def dashboard_stats(self, days: int) -> dict[str, Any]:
        from personai.metrics import stats as stats_service

        try:
            return {"ok": True, "stats": stats_service.stats_overview(int(days))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": str(exc), "stats": None}

    def usage_stats(self, days: int) -> dict[str, Any]:
        from personai.metrics import usage_stats as usage_service

        try:
            return {"ok": True, "stats": usage_service.usage_overview(int(days))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": str(exc), "stats": None}

    def provider_balances(self, refresh: bool) -> dict[str, Any]:
        if not _balance_gate.acquire(timeout=15.0):
            return {"ok": False, "reason": "busy", "cards": []}
        try:
            from personai.providers.balances import provider_balances

            return {"ok": True, "cards": provider_balances(refresh=bool(refresh))}
        except Exception:  # noqa: BLE001
            _log.warning("余额查询失败", exc_info=True)
            return {"ok": False, "reason": "failed", "cards": []}
        finally:
            _balance_gate.release()

    def full_session_detail(self, session_id: str) -> dict[str, Any] | None:
        detail = self._harness.detail(session_id, message_limit=500, turn_limit=500)
        if detail is None:
            return None
        while detail["paging"]["hasMore"]:
            after_version = int(detail["paging"]["nextVersion"])
            updates = self._harness.messages(session_id, after_version=after_version, limit=500)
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
        detail["counts"]["messages"] = max(int(detail["counts"]["messages"]), len(detail["messages"]))
        if detail.get("session", {}).get("kind") == "chat":
            from personai.agent.compaction_store import latest_summary

            detail["compactionSummary"] = latest_summary(session_id)
        return detail

    def session_updates(self, session_id: str, after_version: int, limit: int) -> dict[str, Any] | None:
        return self._harness.messages(session_id, after_version=int(after_version), limit=int(limit))

    def list_sessions(
        self, status: str = "", kind: str = "", include_children: bool = False, limit: int = 80
    ) -> list[dict[str, Any]]:
        return self._harness.list_runs(
            status=status,
            kind=kind,
            include_children=bool(include_children),
            limit=int(limit),
            exclude_conversation_channel="pet",
        )

    def delete_session(self, session_id: str) -> dict[str, Any]:
        try:
            ok = self._harness.delete(str(session_id or "").strip())
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return {"ok": bool(ok), "error": error, "snapshot": self.snapshot()}

    def rename_session(self, session_id: str, title: str) -> dict[str, Any]:
        try:
            ok = self._harness.rename(str(session_id or "").strip(), str(title or ""))
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return {"ok": bool(ok), "error": error, "snapshot": self.snapshot()}

    def archive_session(self, session_id: str, archived: bool = True) -> dict[str, Any]:
        try:
            ok = self._harness.set_archived(str(session_id or "").strip(), bool(archived))
            error = "" if ok else "未找到该会话记录"
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
        return {"ok": bool(ok), "error": error, "snapshot": self.snapshot()}

    def cancel_session(self, session_id: str) -> dict[str, Any]:
        result = self._harness.cancel(session_id)
        return {"result": result, "snapshot": self.snapshot()}

    def retry_session(self, session_id: str, turn_id: str, client_submit_id: str) -> dict[str, Any]:
        result = self._harness.send(
            session_id, command_type="retry_turn", content=turn_id, client_submit_id=client_submit_id
        )
        return {"result": result, "snapshot": self.snapshot()}

    def start_chat(
        self,
        text: str,
        root: str = "",
        preset: str = "read-only",
        attachments: object = None,
        reasoning_effort: str = 'default',
    ) -> dict[str, Any]:
        from personai.agent.harness import normalize_conversation_input

        try:
            refs = parse_attachment_refs(attachments)
            content = normalize_conversation_input(text, has_attachments=bool(refs))
            started = self._harness.start_conversation(
                content,
                channel="desktop",
                workspace_root=root,
                permission_preset=preset,
                attachments=refs or None, reasoning_effort=reasoning_effort,
            )
            result: dict[str, Any] = {"ok": True, "taskId": str(started.get("sessionId") or "")}
        except (ValueError, RuntimeError) as exc:
            result = {"ok": False, "error": str(exc)}
        return {"result": result, "snapshot": self.snapshot()}

    def continue_session(
        self,
        session_id: str,
        content: str,
        client_submit_id: str,
        attachments: object = None,
        delivery: str = "queue",
    ) -> dict[str, Any]:
        try:
            refs = parse_attachment_refs(attachments)
        except (TypeError, ValueError) as exc:
            result: dict[str, Any] = {"ok": False, "reason": "invalid_attachments", "error": str(exc)}
        else:
            result = self._harness.send(
                session_id,
                content=content,
                client_submit_id=client_submit_id,
                attachments=refs or None,
                delivery="steer" if str(delivery or "").strip().lower() == "steer" else "queue",
            )
        return {"result": result, "snapshot": self.snapshot()}

    def update_queued_instruction(
        self, session_id: str, command_id: str, action: str, content: str = ""
    ) -> dict[str, Any]:
        result = self._harness.update_queue(session_id, command_id, action=action, content=content)
        return {"result": result, "snapshot": self.snapshot()}

    def respond_interaction(
        self,
        session_id: str,
        interaction_id: str,
        decision: str,
        content: str,
        client_submit_id: str,
    ) -> dict[str, Any]:
        result = self._harness.respond_interaction(
            session_id, interaction_id, decision, content=content, client_submit_id=client_submit_id
        )
        return {"result": result, "snapshot": self.snapshot()}

    def discussion_command(
        self,
        session_id: str,
        command_type: str,
        *,
        content: str = "",
        target: str = "coordinator",
        agent_id: str = "",
        client_submit_id: str = "",
    ) -> dict[str, Any]:
        result = self._harness.send(
            session_id,
            command_type=command_type,
            content=content,
            target=target,
            agent_id=agent_id,
            client_submit_id=client_submit_id,
        )
        return {"result": result, "snapshot": self.snapshot()}

    def turn_file_changes(self, session_id: str, turn_id: str, file_id: int = 0):
        from personai.agent.file_changes import review
        return review(session_id, turn_id, file_id)

    def undo_turn_files(self, session_id: str, turn_id: str):
        from personai.agent.file_changes import undo
        return undo(session_id, turn_id)

    def turn_diagnostics(self, session_id: str, turn_id: str) -> dict | None:
        from personai.agent.diagnostics import turn_diagnostics
        return turn_diagnostics(session_id, turn_id)

    def stop_command_job(self, session_id: str, job_id: str) -> bool:
        return bool(self._harness.stop_command_job(session_id, job_id))

    def tool_executions(self, session_id: str, before: int = 0, limit: int = 40) -> dict[str, Any] | None:
        try:
            return self._harness.tool_executions(session_id, before=int(before), limit=int(limit))
        except Exception:  # noqa: BLE001
            return None

    def artifacts(self, session_id: str, before: int = 0, limit: int = 40) -> dict[str, Any] | None:
        try:
            return self._harness.artifacts(session_id, before=int(before), limit=int(limit))
        except Exception:  # noqa: BLE001
            return None

    def artifact_evidence(self, session_id: str, artifact_id: str) -> dict[str, Any] | None:
        try:
            return self._harness.artifact_evidence(session_id, artifact_id)
        except Exception:  # noqa: BLE001
            return None

    def verify_artifact(self, session_id: str, artifact_id: str) -> dict[str, Any]:
        if not _artifact_gate.acquire(timeout=10.0):
            return {"ok": False, "reason": "check_busy"}
        try:
            return self._harness.verify_artifact(session_id, artifact_id)
        except Exception:  # noqa: BLE001
            return {"ok": False, "reason": "check_failed"}
        finally:
            _artifact_gate.release()

    def artifact_content(self, session_id: str, artifact_id: str) -> dict[str, Any]:
        if not _artifact_gate.acquire(timeout=10.0):
            return {"ok": False, "reason": "check_busy"}
        try:
            return self._harness.artifact_content(session_id, artifact_id)
        except Exception:  # noqa: BLE001
            return {"ok": False, "reason": "check_failed"}
        finally:
            _artifact_gate.release()

    def open_artifact(self, session_id: str, artifact_id: str, mode: str) -> dict[str, Any]:
        if not _artifact_gate.acquire(timeout=10.0):
            return {"ok": False, "reason": "check_busy"}
        try:
            return self._harness.open_artifact(session_id, artifact_id, mode=mode)
        except Exception:  # noqa: BLE001
            return {"ok": False, "reason": "open_failed"}
        finally:
            _artifact_gate.release()

    def upload_image(self, data_url: str) -> dict[str, Any]:
        from personai.attachments import store as attachment_store

        try:
            payload, media_type = attachment_store.decode_data_url(data_url)
            ref = attachment_store.admit(payload, declared_media_type=media_type)
            return {"ok": True, "attachment": ref.to_json()}
        except attachment_store.AttachmentError as exc:
            return {"ok": False, "error": str(exc), "code": exc.code}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"图片处理失败：{exc}"}

    def message_image(
        self, session_id: str, message_id: str, attachment_id: str, thumbnail: bool = False
    ) -> dict[str, Any]:
        if not _message_image_gate.acquire(timeout=10.0):
            return {"ok": False, "error": "图片读取繁忙，请重试"}
        try:
            from personai.attachments.store import message_image

            return message_image(session_id, message_id, attachment_id, thumbnail=bool(thumbnail))
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "图片读取失败，请重试"}
        finally:
            _message_image_gate.release()

    def session_permissions(self, session_id: str) -> dict[str, Any]:
        from personai.agent import file_permissions

        try:
            return {"ok": True, "policy": file_permissions.ensure(session_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def set_session_permissions(
        self, session_id: str, preset: str, approval: str, revision: int
    ) -> dict[str, Any]:
        from personai.agent import file_permissions

        try:
            policy = file_permissions.set_policy(
                session_id, preset=preset, approval=approval, revision=int(revision)
            )
            return {"ok": True, "policy": policy}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def set_session_workspace(self, session_id: str, path: str, revision: int) -> dict[str, Any]:
        from personai.agent import file_permissions
        from personai.workspace import workspaces

        try:
            policy = file_permissions.set_workspace(session_id, path, revision=int(revision))
            try:
                workspaces.ensure_workspace(policy["root"], activate=True)
                event_bus.publish("admin.settings_changed", {"section": "projects"}, source="web")
            except Exception as exc:  # noqa: BLE001
                _log.warning("切换会话工作区后登记工作空间失败（%s）", type(exc).__name__)
            return {
                "ok": True,
                "policy": policy,
                "workspace": workspace_info_payload(selected_root=policy["root"]),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def slash_commands(self, name: str) -> dict[str, Any]:
        from personai.config import get_personai_dir
        from personai.workspace.slash_commands import slash_commands

        return slash_commands(get_personai_dir(), name)

    def workspace_files(self, root: str = "", query: str = "", limit: int = 30) -> dict[str, Any]:
        from personai.workspace.file_index import list_workspace_files

        target_root = str(root or "").strip()
        if not target_root:
            target_root = str(workspace_info_payload().get("root") or "")
        return list_workspace_files(target_root, query, limit=limit)

    def compact_session(self, session_id: str, focus: str = "") -> dict[str, Any]:
        if not str(session_id or "").strip():
            return {"ok": False, "error": "当前没有可压缩的会话。"}
        if not _compaction_gate.acquire(blocking=False):
            return {"ok": False, "error": "已有上下文压缩正在进行，请稍候。"}
        try:
            from personai.agent.compaction import compact_session_manually

            def complete(messages, **options):
                return self.host.model_service().complete_chat_result(messages, **options)

            return compact_session_manually(str(session_id).strip(), focus=focus, complete=complete)
        except Exception as exc:  # noqa: BLE001
            _log.warning("手动上下文压缩失败（%s）", type(exc).__name__)
            return {
                "ok": False,
                "error": str(exc) if isinstance(exc, ValueError) else "上下文压缩失败，请稍后重试。",
            }
        finally:
            _compaction_gate.release()

    def workspace_info(self) -> dict[str, Any]:
        try:
            return workspace_info_payload()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def set_default_permission_preset(self, preset: str) -> dict[str, Any]:
        try:
            from personai.admin import config as admin_config

            current = admin_config.snapshot("execution")
            values = dict(current["values"])
            values["tools.defaultPermissionPreset"] = str(preset or "").strip()
            admin_config.save("execution", current["revision"], values)
            return workspace_info_payload()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def select_workspace(self, path: str) -> dict[str, Any]:
        try:
            from personai.tools.policy import validate_workspace_root
            from personai.workspace import workspaces

            selected, reason = validate_workspace_root(path)
            if selected is None:
                raise ValueError(reason)
            try:
                workspaces.ensure_workspace(str(selected), activate=True)
                event_bus.publish("admin.settings_changed", {"section": "projects"}, source="web")
            except Exception as exc:  # noqa: BLE001
                _log.warning("登记工作空间失败（%s）", type(exc).__name__)
            return workspace_info_payload(selected_root=str(selected))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def create_workspace(self, name: str, parent_dir: str = "") -> dict[str, Any]:
        try:
            from personai.tools.policy import validate_workspace_root
            from personai.workspace import workspaces

            entry = workspaces.create_workspace(
                name,
                parent_dir or None,
                activate=True,
                validator=validate_workspace_root,
            )
            event_bus.publish("admin.settings_changed", {"section": "projects"}, source="web")
            return workspace_info_payload(selected_root=entry["path"])
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def create_task(self, title: str, desc: str) -> dict[str, Any]:
        self.coordinator.create_canvas_task(title, desc)
        return self.snapshot()

    def create_confirmed_task(
        self,
        title: str,
        desc: str,
        contract: dict[str, Any],
        runtime_kind: str = "chat_api",
        workspace_root: str = "",
        file_preset: str = "read-only",
    ) -> dict[str, Any]:
        from personai.agent.contract import normalize_contract

        try:
            normalized = normalize_contract(contract)
            if not (title.strip() or desc.strip()):
                raise ValueError("请填写任务目标")
            task = self.coordinator.create_canvas_task(
                title,
                desc,
                task_contract=normalized,
                runtime_kind=runtime_kind,
                workspace_root=workspace_root,
                file_preset=file_preset,
            )
            result: dict[str, Any] = {"ok": True, "taskId": task["id"]}
        except (ValueError, TypeError) as exc:
            result = {"ok": False, "error": str(exc)}
        return {"result": result, "snapshot": self.snapshot()}

    def create_planned_task(
        self,
        title: str,
        desc: str,
        contract: dict[str, Any],
        runtime_kind: str = "chat_api",
        workspace_root: str = "",
        file_preset: str = "read-only",
    ) -> dict[str, Any]:
        from personai.agent.contract import normalize_contract

        try:
            normalized = normalize_contract(contract)
            if not (title.strip() or desc.strip()) or len(title + desc) > 15998:
                raise ValueError("请填写任务目标，标题和内容合计不超过 15998 字")
            task = self.coordinator.create_canvas_task(
                title,
                desc,
                task_contract=normalized,
                plan_first=True,
                runtime_kind=runtime_kind,
                workspace_root=workspace_root,
                file_preset=file_preset,
            )
            result: dict[str, Any] = {"ok": True, "taskId": task["id"]}
        except (ValueError, TypeError) as exc:
            result = {"ok": False, "error": str(exc)}
        return {"result": result, "snapshot": self.snapshot()}

    def review_task_plan(
        self, task_id: str, revision: int, action: str, feedback: str = ""
    ) -> dict[str, Any]:
        from personai.agent import planning as task_planning

        try:
            if action == "generate":
                self.coordinator.plan_canvas_task(task_id, int(revision), feedback)
            elif action == "approve":
                if not self.coordinator.approve_canvas_plan(task_id, int(revision)):
                    raise ValueError("启动结果未确认，请查看工作动态，不要重复批准")
            elif action == "cancel":
                task_planning.cancel(task_id, int(revision))
            else:
                raise ValueError("未知计划操作")
            result: dict[str, Any] = {"ok": True, "taskId": task_id}
        except (ValueError, TypeError) as exc:
            result = {"ok": False, "error": str(exc)}
        return {"result": result, "snapshot": self.snapshot()}

    def start_task(self, task_id: str) -> dict[str, Any]:
        self.coordinator.start_canvas_task(task_id)
        return self.snapshot()

    def stop_task(self, task_id: str) -> dict[str, Any]:
        self.coordinator.stop_canvas_task(task_id)
        return self.snapshot()

    def remove_task(self, task_id: str) -> dict[str, Any]:
        tid = str(task_id or "")
        try:
            self.coordinator.stop_canvas_task(tid)
        except Exception:  # noqa: BLE001
            pass
        try:
            task_service.remove_task(tid, source="task_canvas")
        except Exception:  # noqa: BLE001
            pass
        return self.snapshot()

    def attach_helper_to_task(self, member_id: str, task_id: str) -> dict[str, Any]:
        member = members_store.get_member(member_id)
        if member is not None:
            self.coordinator.attach_member_to_task(member_id, task_id)
        return self.snapshot()

    def rework_request(self, session_id: str, note: str) -> dict[str, Any]:
        return self._harness.rework_request(session_id, note=note)

    def create_rework_task(self, session_id: str, note: str) -> dict[str, Any]:
        request = self._harness.rework_request(session_id, note=note)
        if not request.get("ok"):
            return {"result": request, "snapshot": self.snapshot()}
        task = self.coordinator.create_canvas_task(
            request["title"],
            request["desc"],
            **({"plan_first": True} if request.get("planFirst") else {}),
            **({"task_contract": request["taskContract"]} if request.get("taskContract") else {}),
        )
        result = {**request, "reason": "rework_task_created", "taskId": str(task.get("id") or "")}
        return {"result": result, "snapshot": self.snapshot()}

    # ── Scheduled Automations (定时委托) ──

    def scheduled_jobs(self) -> dict[str, Any]:
        from personai.workspace import scheduled_tasks

        try:
            return {"ok": True, "jobs": scheduled_tasks.list_enriched_jobs()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "jobs": [], "error": str(exc)}

    def save_scheduled_job(self, draft: dict[str, Any]) -> dict[str, Any]:
        from personai.workspace import scheduled_tasks

        if not isinstance(draft, dict) or not str(draft.get("name") or "").strip():
            return {
                "ok": False,
                "jobs": scheduled_tasks.list_enriched_jobs(seed_if_missing=False),
                "error": "请填写定时委托名称",
            }
        saved = scheduled_tasks.upsert_job(draft)
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if saved is None:
            return {"ok": False, "jobs": jobs, "error": "保存定时委托失败，请检查配置项"}
        enriched = next((item for item in jobs if item.get("id") == saved.get("id")), saved)
        return {"ok": True, "job": enriched, "jobs": jobs}

    def toggle_scheduled_job(self, job_id: str, enabled: bool) -> dict[str, Any]:
        from personai.workspace import scheduled_tasks

        updated = scheduled_tasks.set_job_enabled(job_id, bool(enabled))
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if updated is None:
            return {"ok": False, "jobs": jobs, "error": "未找到该定时委托"}
        return {"ok": True, "jobs": jobs}

    def remove_scheduled_job(self, job_id: str) -> dict[str, Any]:
        from personai.workspace import scheduled_tasks

        removed = scheduled_tasks.remove_job(job_id)
        jobs = scheduled_tasks.list_enriched_jobs(seed_if_missing=False)
        if not removed:
            return {"ok": False, "jobs": jobs, "error": "未找到该定时委托"}
        return {"ok": True, "jobs": jobs}

    def run_scheduled_job_now(self, job_id: str) -> dict[str, Any]:
        from personai.services.scheduled_job_runner import run_scheduled_job_now

        reply = run_scheduled_job_now(job_id, coordinator=self.coordinator)
        if reply.get("kind") == "task":
            reply["snapshot"] = self.snapshot()
        return reply

    # ── Companion Life Cabin (anon 的日常) ──

    def companion_life(self) -> dict[str, Any]:
        from personai.services import companion_life

        try:
            return companion_life.companion_life_snapshot()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def trigger_bili_surf_now(self) -> dict[str, Any]:
        from personai.services import companion_life

        reply = companion_life.trigger_bili_surf_now(coordinator=self.coordinator)
        if reply.get("taskId") or reply.get("sessionId"):
            reply["snapshot"] = self.snapshot()
        return reply

    def enable_auto_bili_surf(self, every_minutes: int = 180) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.enable_auto_bili_surf(every_minutes=every_minutes)

    def act_companion_comment(self, comment_id: str, action: str) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.act_companion_comment(comment_id, action)

    def delete_companion_observation(self, obs_id: str) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.delete_companion_observation(obs_id)

    def write_companion_diary_now(self) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.write_companion_diary_now(background=True)

    def companion_storyboard(self, bvid: str) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.companion_storyboard(bvid)

    def save_companion_life_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        from personai.services import companion_life

        return companion_life.save_companion_life_settings(payload)
