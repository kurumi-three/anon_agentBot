"""桌宠空间的无界面任务运行协调器。

新委托统一交给当前桌宠，历史成员绑定仅为兼容保留。
执行经 HarnessRuntime 交给 AgentHost。所有可见进度由
Agent Session、Task Event 和桌宠空间 React 界面消费。
"""
from __future__ import annotations

from typing import Callable, Iterable, Optional

from PySide6.QtCore import QObject, Signal

from personai.workspace import member_profiles
from personai.workspace import members as members_store
from personai.prompts import protocols as prompt_protocols
from personai.workspace import task_service
from personai.agent.harness import HarnessController, HarnessRuntime, HarnessSpec
from personai.agent.host import get_agent_host
from personai.agent.runtime import RuntimeEvents, RuntimeLaunchError
from personai.agent.collaboration_events import DiscussionEvents
from personai.prompts.assistant_identity import ASSISTANT_ID, assistant_identity


def _member_ids(values: Optional[Iterable[object]]) -> list[str]:
    out: list[str] = []
    for value in values or []:
        member_id = str(value or "").strip()
        if member_id and member_id not in out:
            out.append(member_id)
    return out


class _TaskCollaborationBridge(QObject):
    """多 Agent 委派信号桥：后台回调 → 主线程任务状态。"""

    sig_summary = Signal(str)
    sig_error = Signal(str)
    sig_finished = Signal()

    def __init__(
        self,
        participant_ids: set[str],
        on_finished_cb: Callable[["_TaskCollaborationBridge"], None],
        *,
        summary_target: Callable[[str], None],
        error_target: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.participant_ids = set(participant_ids)
        self._on_finished_cb = on_finished_cb
        self._summary_target = summary_target
        self._error_target = error_target
        self._harness = HarnessRuntime()
        self._session_id = ""

        self.sig_summary.connect(self._on_summary)
        self.sig_error.connect(self._on_error)
        self.sig_finished.connect(self._on_finished)

    def start(
        self,
        topic: str,
        participants: list[dict],
        *,
        workspace_id: str = "",
    ) -> None:
        events = DiscussionEvents(
            on_summary=self.sig_summary.emit,
            on_error=self.sig_error.emit,
            on_finished=self.sig_finished.emit,
        )

        try:
            result = self._harness.start(
                HarnessSpec(
                    objective=topic,
                    strategy="sequential",
                    workspace_id=workspace_id,
                    participant_ids=tuple(str(member["id"]) for member in participants),
                ),
                collaboration_events=events,
            )
            self._session_id = result["sessionId"]
        except Exception as exc:
            self.sig_error.emit(str(exc))
            self.sig_finished.emit()

    def cancel(self) -> None:
        if self._session_id:
            self._harness.cancel(self._session_id)

    def _on_summary(self, text: str) -> None:
        self._summary_target(text)

    def _on_error(self, message: str) -> None:
        self._error_target(message)

    def _on_finished(self) -> None:
        self._session_id = ""
        if self._on_finished_cb:
            self._on_finished_cb(self)


class _TaskRunBridge(QObject):
    """单能力帮手执行委托：AgentHost Runtime → 主线程任务状态。"""

    sig_done = Signal(str)
    sig_error = Signal(str)
    sig_finished = Signal(str)

    def __init__(
        self,
        member: dict,
        on_done: Callable[[str], None],
        on_error: Callable[[str], None],
        on_finished_cb: Callable[["_TaskRunBridge"], None],
    ) -> None:
        super().__init__()
        self._member = dict(member)
        self.participant_ids = {str(member.get("id") or "")}
        self._on_done = on_done
        self._on_error = on_error
        self._on_finished_cb = on_finished_cb
        self._host = get_agent_host()
        self._harness = HarnessRuntime(controller=HarnessController(host=self._host))
        self._session_id = ""
        self._did_finish = False

        self.sig_done.connect(self._on_thread_done)
        self.sig_error.connect(self._on_thread_error)
        self.sig_finished.connect(self._on_runtime_finished)

    def start(self, task: dict) -> None:
        member = self._member
        if member.get("id") == ASSISTANT_ID:
            from personai.agent import planning as task_planning
            plan = task.get('planReview')
            title = str(task.get("title") or "").strip()
            description = str(task.get("desc") or "").strip()
            content = title + (("\n\n" + description) if description else "")
            try:
                result = self._harness.start(
                    HarnessSpec(objective=content or "未命名任务", title=title,
                                workspace_id=str(task.get("id") or ""),
                                task_contract=task.get("taskContract"),
                                approved_plan=task_planning.approved_snapshot(task) if plan else None,
                                runtime_kind=str(task.get("runtimeKind") or "chat_api"),
                                approval_available=task.get("approvalAvailable", True) is True,
                                file_policy={"root": str(task.get("workspaceRoot") or ""),
                                             "preset": str(task.get("filePreset") or "read-only")}),
                    runtime_events=RuntimeEvents(
                        on_message=self.sig_done.emit, on_error=self.sig_error.emit,
                        on_finished=self.sig_finished.emit,
                    ),
                )
                self._session_id = str(result.get("sessionId") or "")
                if plan:
                    task_planning.record_launch(task['id'], plan['revision'], self._session_id)
            except RuntimeLaunchError as exc:
                if plan:
                    task_planning.record_launch(task['id'], plan['revision'], exc.session_id, failed=True)
                return
            except Exception as exc:
                if plan:
                    task_planning.record_launch(task['id'], plan['revision'], failed=True)
                self.sig_error.emit(str(exc))
            return
        name = str(member.get("name") or "")
        work_profile = member_profiles.member_work_prompt(
            member,
            fallback="按目标和约束独立完成分配的工作",
        )
        title = str(task.get("title") or "").strip()
        description = str(task.get("desc") or "").strip()
        content = title + (("\n\n" + description) if description else "")
        content = content or "未命名任务"
        system = prompt_protocols.build_worker_prompt(
            session_kind="task",
            agent_name=name,
            work_profile=work_profile,
            objective=content,
            peers="（单 Agent 执行）",
            assignment="独立完成用户交给主桌宠的当前委托，并返回可直接使用的结果。",
            output_contract=(
                "直接给出可用结果，不寒暄；必要时列出假设、风险和下一步。"
                "控制在 600 字以内。"
            ),
        )
        target = self._host.resolve_target_for_member(
            str(member.get("id") or "")
        )
        if target is None:
            self.sig_error.emit("找不到这个能力帮手对应的 AgentTarget。")
            return
        runtime_events = RuntimeEvents(
            on_message=self.sig_done.emit,
            on_error=self.sig_error.emit,
            on_finished=self.sig_finished.emit,
        )
        try:
            result = self._harness.start(
                HarnessSpec(
                    objective=content,
                    target_id=target["id"],
                    system_prompt=system,
                    title=title,
                    workspace_id=str(task.get("id") or ""),
                    approval_available=task.get("approvalAvailable", True) is True,
                ),
                runtime_events=runtime_events,
            )
            self._session_id = str(result.get("sessionId") or "")
        except RuntimeLaunchError:
            # AgentHost 已经通过标准化回调报告错误与终局。
            return
        except Exception as exc:  # noqa: BLE001
            self.sig_error.emit(str(exc))

    def cancel(self) -> None:
        if self._session_id:
            self._harness.cancel(self._session_id)

    def _on_thread_done(self, full: str) -> None:
        self._on_done(full)
        self._finish()

    def _on_thread_error(self, message: str) -> None:
        self._on_error(message)
        self._finish()

    def _on_runtime_finished(self, _status: str) -> None:
        self._finish()

    def _finish(self) -> None:
        if self._did_finish:
            return
        self._did_finish = True
        if self._on_finished_cb:
            self._on_finished_cb(self)


class WorkspaceManager(QObject):
    """桌宠空间任务运行管理器。app 生命周期内持有一个实例。"""

    canvas_changed = Signal()

    def __init__(self, mode: str = "default") -> None:
        super().__init__()
        _ = mode
        self._bridges: list[object] = []
        self._task_bridges: dict[str, object] = {}
        self._task_links: dict[str, list[str]] = {
            str(task.get("id") or ""): _member_ids(task.get("memberIds"))
            for task in task_service.list_tasks()
            if str(task.get("id") or "")
        }

    def create_canvas_task(self, title: str = "", desc: str = "", *, task_contract: Optional[dict] = None,
                           plan_first: bool = False, runtime_kind: str = "chat_api", workspace_root: str = "",
                           file_preset: str = "read-only") -> dict:
        task = task_service.create_task(title, desc, source="desktop", task_contract=task_contract, plan_first=plan_first,
            runtime_kind=runtime_kind, workspace_root=workspace_root, file_preset=file_preset)
        self._task_links[task["id"]] = []
        return task

    def has_running_tasks(self) -> bool:
        """有任务桥在跑（供互聊等后台行为判断「是否空闲」）。"""
        return bool(self._task_bridges)

    def task_overview(self) -> list[dict]:
        out: list[dict] = []
        assistant = assistant_identity()
        for task in task_service.list_tasks():
            task_id = str(task.get("id") or "")
            links = self._task_links.setdefault(
                task_id,
                _member_ids(task.get("memberIds")),
            )
            valid_links = [
                member_id
                for member_id in links
                if members_store.get_member(member_id) is not None
            ]
            if valid_links != links:
                self._task_links[task_id] = valid_links
                links = valid_links
            item = dict(task)
            if 'planReview' in task:
                from personai.agent.planning import view
                item['planReview'] = view(task)
            item["assistantId"] = ASSISTANT_ID
            item["assistantName"] = assistant["name"]
            item["running"] = task_id in self._task_bridges
            item["status"] = (
                "running"
                if item["running"]
                else str(task.get("status") or "pending")
            )
            item["linkedCount"] = len(links)
            item["linkedMembers"] = [
                {
                    "id": member_id,
                    "name": str(
                        (members_store.get_member(member_id) or {}).get("name")
                        or "能力帮手"
                    ),
                    "tint": str(
                        (members_store.get_member(member_id) or {}).get("tint")
                        or "#8cb4ff"
                    ),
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
        links = self._task_links.setdefault(
            normalized_task_id,
            _member_ids(task.get("memberIds")),
        )
        if normalized_member_id in links:
            return False
        links.append(normalized_member_id)
        task_service.update_task(
            normalized_task_id,
            memberIds=list(links),
            source="desktop",
        )
        return True

    def start_canvas_task(self, task_id: str) -> bool:
        return self._start_task(str(task_id or "").strip())

    def plan_canvas_task(self, task_id: str, revision: int, feedback: str = '') -> dict:
        from personai.agent import planning as task_planning
        if task_id in self._task_bridges:
            raise ValueError('任务正在执行，不能重新规划')
        return task_planning.request(task_id, revision, feedback)

    def approve_canvas_plan(self, task_id: str, revision: int) -> bool:
        from personai.agent import planning as task_planning
        if task_id in self._task_bridges:
            raise ValueError('任务已经启动')
        task_planning.approve(task_id, revision)
        # The durable claim is already reserved, before any execution starts.
        return self._start_task(task_id, approved=True)

    def stop_canvas_task(self, task_id: str) -> bool:
        normalized_id = str(task_id or "").strip()
        if normalized_id not in self._task_bridges:
            return False
        self._stop_task(normalized_id)
        return True

    def _start_task(self, task_id: str, *, approved: bool = False) -> bool:
        if not task_id or task_id in self._task_bridges:
            return False
        task = task_service.get_task(task_id)
        if task is None:
            return False
        if task.get('planReview') is not None and not approved:
            return False
        # New desktop runs belong to the pet, including retries of old tasks.
        # Historical sessions and participant records remain intact.
        links = [ASSISTANT_ID]

        def on_done(text: str) -> None:
            task_service.complete_task(
                task_id,
                text,
                member_ids=links,
                source="desktop",
            )

        def on_error(message: str) -> None:
            task_service.fail_task(
                task_id,
                message,
                member_ids=links,
                source="desktop",
            )

        bridge = _TaskRunBridge(
            assistant_identity(), on_done, on_error, self._on_task_bridge_finished,
        )
        self._register_task_bridge(task_id, bridge)
        bridge.start(task)
        return True

    def _register_task_bridge(self, task_id: str, bridge: object) -> None:
        setattr(bridge, "_task_id", task_id)
        self._bridges.append(bridge)
        self._task_bridges[task_id] = bridge
        task_service.mark_running(
            task_id,
            member_ids=[ASSISTANT_ID],
            source="desktop",
        )

    def _on_task_bridge_finished(self, bridge: object) -> None:
        if bridge in self._bridges:
            self._bridges.remove(bridge)
        task_id = str(getattr(bridge, "_task_id", "") or "")
        if task_id and self._task_bridges.get(task_id) is bridge:
            self._task_bridges.pop(task_id, None)

    def _stop_task(self, task_id: str) -> None:
        bridge = self._task_bridges.get(task_id)
        if bridge is None:
            return
        cancel = getattr(bridge, "cancel", None)
        if callable(cancel):
            cancel()
        task_service.stop_task(
            task_id,
            reason="user_requested",
            source="desktop",
        )

    def shutdown(self) -> None:
        for bridge in list(self._bridges):
            cancel = getattr(bridge, "cancel", None)
            if callable(cancel):
                cancel()
        self._bridges.clear()
        self._task_bridges.clear()
        self._task_links.clear()

    @property
    def task_links(self) -> dict[str, list[str]]:
        return {key: list(value) for key, value in self._task_links.items()}
