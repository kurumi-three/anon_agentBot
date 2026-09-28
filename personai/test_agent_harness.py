from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from personai.agent import sessions as agent_sessions
from personai import members
from personai.agent.harness import HarnessController, HarnessRuntime, HarnessSpec
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeAdapterRegistry, RuntimeEvents
from personai.agent.targets import AgentTargetCatalog
from personai.event_bus import get_event_bus


class _FakeHost:
    def __init__(self) -> None:
        self.calls = []
        self.cancelled = []

    def start_agent(self, target_id: str, **kwargs):
        self.calls.append((target_id, kwargs))
        return {"sessionId": "session-1", "turnId": "turn-1"}

    def cancel_session(self, session_id: str):
        self.cancelled.append(session_id)
        return {"ok": True, "reason": "cancel_requested", "sessionId": session_id}


class HarnessContractTest(unittest.TestCase):
    def test_single_spec_defaults_to_the_pet_without_a_member(self) -> None:
        from personai.assistant_identity import ASSISTANT_TARGET_ID

        spec = HarnessSpec(objective="Review")
        self.assertEqual(spec.target_id, ASSISTANT_TARGET_ID)
        self.assertEqual(spec.to_dict()["assistantId"], "pet")

    def test_multi_spec_rejects_single_target(self) -> None:
        with self.assertRaisesRegex(ValueError, "target_id"):
            HarnessSpec(
                objective="Discuss",
                strategy="sequential",
                target_id="target",
                participant_ids=("a", "b"),
            )

    def test_controller_reuses_agent_host_and_persists_spec_argument(self) -> None:
        host = _FakeHost()
        controller = HarnessController(host=host)
        result = controller.start(
            HarnessSpec(
                objective="Review the change",
                target_id="architect",
                workspace_id="desk",
            ),
            runtime_events=RuntimeEvents(),
        )
        self.assertEqual(result["runId"], "session-1")
        target_id, request = host.calls[0]
        self.assertEqual(target_id, "architect")
        self.assertEqual(request["kind"], "task")
        self.assertEqual(request["workspace_id"], "desk")
        self.assertEqual(request["harness_spec"]["schemaVersion"], 1)

    def test_cancel_routes_to_agent_host(self) -> None:
        host = _FakeHost()
        controller = HarnessController(host=host)
        result = controller.cancel("session-1")
        self.assertTrue(result["ok"])
        self.assertEqual(host.cancelled, ["session-1"])

    def test_multi_agent_requires_collaboration_events(self) -> None:
        controller = HarnessController(host=_FakeHost())
        with patch("personai.members.get_member", side_effect=lambda value: {"id": value}):
            with self.assertRaisesRegex(ValueError, "collaboration_events"):
                controller.start(
                    HarnessSpec(
                        objective="Discuss",
                        strategy="sequential",
                        participant_ids=("a", "b"),
                    ),
                    runtime_events=RuntimeEvents(),
                )


class _HarnessStoreCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        self.host = AgentHost()
        self.enterContext(patch("personai.agent.host._default_host", self.host))
        self.addCleanup(self.host.clear_runtime_bindings)
        self.bus = get_event_bus()
        self.bus.clear_history()
        self.addCleanup(self.bus.clear_history)
        self.runtime = HarnessRuntime()

    def create(self, **kwargs) -> dict:
        return agent_sessions.create_session(**{"kind": "discussion", **kwargs})


class HarnessRuntimeTest(_HarnessStoreCase):
    def test_missing_run_and_unsupported_input(self) -> None:
        self.assertIsNone(self.runtime.snapshot("missing"))
        self.assertIsNone(self.runtime.messages("missing"))
        self.assertEqual(self.runtime.inbox("missing"), [])
        self.assertEqual(self.runtime.send("missing", "Hello")["reason"], "session_not_found")
        session = self.create(kind="unsupported")
        self.assertEqual(
            self.runtime.send(session["id"], "Hello")["reason"], "unsupported_session_type",
        )

    def test_snapshot_reports_durable_execution_status_not_acceptance(self) -> None:
        spec = HarnessSpec(objective="Review", strategy="sequential", participant_ids=("a",))
        session = self.create(
            title="Review", workspace_id="desk", harness_spec=spec.to_dict(),
            participants=[{"id": "a", "name": "Reviewer"}],
        )
        run_id = session["id"]
        agent_sessions.append_message(run_id, role="assistant", kind="speaker", content="Ready")
        self.host.register_runtime(run_id, cancel=lambda: None)
        snapshot = self.runtime.snapshot(run_id)
        self.assertEqual(snapshot["runId"], run_id)
        self.assertEqual(snapshot["workspaceId"], "desk")
        self.assertEqual(snapshot["participants"][0]["id"], "a")
        self.assertEqual(snapshot["harnessSpec"], spec.to_dict())
        self.assertEqual(snapshot["messageCount"], 1)
        self.assertEqual(snapshot["latestVersion"], 1)
        self.assertTrue(snapshot["cancellable"])
        self.assertFalse(snapshot["controllable"])
        for status in ("running", "pausing", "paused", "completed", "failed", "cancelled", "interrupted"):
            with self.subTest(status=status):
                agent_sessions.set_session_status(run_id, status)
                snapshot = self.runtime.snapshot(run_id)
                self.assertEqual(snapshot["status"], status)
                self.assertEqual(snapshot["phase"], status)
                self.assertNotIn("accepted", snapshot)

    def test_snapshot_projects_pending_interaction_without_changing_status(self) -> None:
        session = self.create()
        with patch.object(self.host, "list_pending_interactions", return_value=[{"id": "approval"}]):
            snapshot = self.runtime.snapshot(session["id"])
        self.assertEqual(snapshot["phase"], "waiting_for_input")
        self.assertEqual(snapshot["status"], "running")
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "running")

    def test_messages_are_incremental_and_survive_new_facade(self) -> None:
        session = self.create()
        for content in ("One", "Two", "Three"):
            agent_sessions.append_message(session["id"], role="assistant", kind="speaker", content=content)
        first = self.runtime.messages(session["id"], limit=2)
        self.assertEqual([m["content"] for m in first["messages"]], ["One", "Two"])
        self.assertTrue(first["hasMore"])
        second = HarnessRuntime().messages(session["id"], after_version=first["nextVersion"])
        self.assertEqual([m["content"] for m in second["messages"]], ["Three"])
        self.assertFalse(second["hasMore"])
        empty = self.runtime.messages(session["id"], after_version=second["nextVersion"])
        self.assertEqual(empty["messages"], [])
        self.assertEqual(empty["nextVersion"], second["nextVersion"])

    def test_inbox_filters_before_limit_and_never_claims_commands(self) -> None:
        session = self.create()
        commands = []
        # Equal timestamps must still preserve insertion order across statuses.
        with patch("personai.agent.sessions._now_iso", return_value="2026-09-17T00:00:00.000Z"):
            for index, status in enumerate(("completed", "failed", "cancelled", "pending", "processing", "pending")):
                command = agent_sessions.create_session_command(
                    session["id"], "append_instruction", content=str(index), client_submit_id=str(index),
                )
                agent_sessions.update_session_command(command["id"], status=status)
                commands.append(command)
        inbox = self.runtime.inbox(session["id"], limit=2)
        self.assertEqual([c["id"] for c in inbox], [c["id"] for c in commands[3:5]])
        self.assertEqual([c["status"] for c in inbox], ["pending", "processing"])
        self.assertEqual(HarnessRuntime().inbox(session["id"], limit=2), inbox)

    def test_send_uses_session_type_and_preserves_submit_id(self) -> None:
        for kind, target, expected in (
            ("task", "", "input"), ("discussion", "", "append_instruction"),
            ("delegation", "", "append_instruction"), ("discussion-agent", "target-a", "input"),
        ):
            with self.subTest(kind=kind):
                session = self.create(kind=kind, agent_target_id=target)
                with patch("personai.agent.session_service.dispatch_session_command", return_value={"ok": True}) as dispatch:
                    result = self.runtime.send(session["id"], "Update", client_submit_id="stable-id")
                self.assertEqual(dispatch.call_args.args, (session["id"], expected))
                self.assertEqual(dispatch.call_args.kwargs["client_submit_id"], "stable-id")
                self.assertEqual(result["clientSubmitId"], "stable-id")

    def test_controls_accept_empty_text_and_append_is_idempotent(self) -> None:
        session = self.create(participants=[{"id": "a", "name": "Builder"}])
        run_id = session["id"]
        received = []
        self.host.register_runtime(run_id, cancel=lambda: None, control=received.append)
        first = self.runtime.send(run_id, "Add checks", target="a")
        duplicate = self.runtime.send(run_id, "Add checks", target="a", client_submit_id=first["clientSubmitId"])
        self.assertTrue(first["ok"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(first["commandId"], duplicate["commandId"])
        self.assertEqual(len(received), 1)
        paused = self.runtime.send(run_id, command_type="pause")
        self.assertTrue(paused["ok"])
        self.assertEqual(self.runtime.snapshot(run_id)["phase"], "pausing")
        agent_sessions.set_session_status(run_id, "paused")
        for command_type, agent_id in (("resume", ""), ("retry_agent", "a"), ("reconverge", "")):
            result = self.runtime.send(run_id, command_type=command_type, agent_id=agent_id)
            self.assertTrue(result["ok"], result)
        self.assertEqual(
            [c["command_type"] for c in received],
            ["append_instruction", "pause", "resume", "retry_agent", "reconverge"],
        )
        self.assertEqual(len({c["client_submit_id"] for c in received}), 5)

    def test_unavailable_controls_fail_without_leaving_pending_work(self) -> None:
        session = self.create()
        self.host.register_runtime(session["id"], cancel=lambda: None)
        result = self.runtime.send(session["id"], "New requirement")
        self.assertFalse(result["ok"])
        self.assertEqual(self.runtime.inbox(session["id"]), [])
        self.assertFalse(self.runtime.snapshot(session["id"])["controllable"])

    def test_subscriptions_filter_descendants_and_release_listeners(self) -> None:
        root = self.create()
        child = self.create(parent_session_id=root["id"])
        unrelated = self.create()
        observed, direct, raw = [], [], []
        baseline = self.bus.subscriber_count
        releases = [
            self.runtime.subscribe(root["id"], observed.append),
            self.runtime.subscribe(root["id"], direct.append, include_descendants=False),
            self.runtime.subscribe(root["id"], raw.append, raw=True),
        ]
        for release in releases:
            self.addCleanup(release)
        for session in (root, child, unrelated):
            agent_sessions.append_message(session["id"], role="assistant", kind="speaker", content="Hello")
        self.assertEqual([e["payload"]["sessionId"] for e in observed], [root["id"], child["id"]])
        self.assertEqual([e["type"] for e in observed], ["workspace.message.created"] * 2)
        self.assertEqual(len(direct), 1)
        self.assertEqual([e["type"] for e in raw], ["agent.message.created"] * 2)
        for release in releases:
            release()
        self.assertEqual(self.bus.subscriber_count, baseline)

    def test_cancel_uses_controller_without_requiring_content(self) -> None:
        host = _FakeHost()
        runtime = HarnessRuntime(controller=HarnessController(host=host))
        result = runtime.send("session-1", command_type="cancel")
        self.assertTrue(result["ok"])
        self.assertEqual(result["commandType"], "cancel")
        self.assertEqual(host.cancelled, ["session-1"])


class HarnessMultiAgentFlowTest(_HarnessStoreCase):
    def run_sequential(self, *, cancel: bool) -> None:
        from personai.agent.collaboration_events import DiscussionEvents
        from personai.test_agent_runtime import _FakeAdapter, _FakeHandle

        started, finished = threading.Event(), threading.Event()

        class Handle(_FakeHandle):
            def start(self) -> None:
                super().start()
                started.set()
                if not cancel:
                    self.complete("Child result")

        class Adapter(_FakeAdapter):
            def _make(self, events):
                handle = Handle(events)
                self.handles.append(handle)
                return handle

        adapter = Adapter()
        self.host.register_runtime_adapter(adapter, replace=True)
        workers = [members.add_member(name, "Review risks") for name in ("Builder", "Reviewer")]
        spec = HarnessSpec(
            objective="Review together", strategy="sequential", workspace_id="desk",
            participant_ids=tuple(m["id"] for m in workers),
        )
        with (
            patch("personai.provider_client.resolve_model_config", return_value={}),
            patch("personai.agent.execution.complete_chat", return_value="Final summary") as summarize,
        ):
            result = self.runtime.start(spec, collaboration_events=DiscussionEvents(on_finished=finished.set))
            run_id = result["runId"]
            try:
                self.assertTrue(started.wait(5), "Child agent did not start")
                if cancel:
                    self.assertTrue(self.runtime.cancel(run_id)["ok"])
                self.assertTrue(finished.wait(5), "Coordinator did not finish")
            finally:
                if not finished.is_set():
                    self.runtime.cancel(run_id)
                    finished.wait(5)
        detail = self.runtime.detail(run_id)
        expected = "cancelled" if cancel else "completed"
        self.assertEqual(detail["session"]["status"], expected)
        self.assertEqual(detail["harnessSpec"], spec.to_dict())
        self.assertEqual(len(detail["children"]), 1 if cancel else 2)
        for child in detail["children"]:
            self.assertEqual(child["parent_session_id"], run_id)
            self.assertTrue(child["parent_turn_id"])
            self.assertEqual(child["status"], expected)
            self.assertFalse(self.host.has_runtime(child["id"]))
        self.assertFalse(self.host.has_runtime(run_id))
        if cancel:
            self.assertTrue(adapter.handles[0].cancelled)
            summarize.assert_not_called()
        else:
            summarize.assert_called_once()
            self.assertIn("Final summary", [m["content"] for m in detail["messages"]])

    def test_sequential_agents_persist_parent_child_results(self) -> None:
        self.run_sequential(cancel=False)

    def test_cancelling_sequential_run_cancels_live_child(self) -> None:
        self.run_sequential(cancel=True)

    def test_sequential_controls_apply_at_safe_checkpoint(self) -> None:
        from personai.agent.collaboration_events import DiscussionEvents
        from personai.test_agent_runtime import _FakeAdapter, _FakeHandle
        from personai.agent import collaboration_control as agent_discussion_control_service

        first_started = threading.Event()
        release_first = threading.Event()
        finished = threading.Event()

        class Handle(_FakeHandle):
            def start(self) -> None:
                super().start()
                if len(adapter.handles) == 1:
                    first_started.set()
                    self.assert_release()
                else:
                    self.complete("Child result")

            def assert_release(self) -> None:
                if not release_first.wait(5):
                    raise RuntimeError("test release timeout")
                self.complete("Child result")

        class Adapter(_FakeAdapter):
            def _make(self, events):
                handle = Handle(events)
                self.handles.append(handle)
                return handle

        adapter = Adapter()
        self.host.register_runtime_adapter(adapter, replace=True)
        workers = [members.add_member(name, "Review risks") for name in ("Builder", "Reviewer")]
        spec = HarnessSpec(
            objective="Review together", strategy="sequential", workspace_id="desk",
            participant_ids=tuple(m["id"] for m in workers),
        )
        with (
            patch("personai.provider_client.resolve_model_config", return_value={}),
            patch("personai.agent.execution.complete_chat", return_value="Final summary"),
        ):
            result = self.runtime.start(
                spec,
                collaboration_events=DiscussionEvents(on_finished=finished.set),
            )
            run_id = result["runId"]
            self.assertTrue(first_started.wait(5))
            instruction = self.runtime.send(
                run_id,
                "请补充迁移风险",
                target=workers[0]["id"],
            )
            pause = self.runtime.send(run_id, command_type="pause")
            self.assertTrue(instruction["ok"], instruction)
            self.assertTrue(pause["ok"], pause)
            release_first.set()
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if agent_sessions.get_session(run_id)["status"] == "paused":
                    break
                __import__("time").sleep(0.02)
            self.assertEqual(agent_sessions.get_session(run_id)["status"], "paused")
            resume = self.runtime.send(run_id, command_type="resume")
            self.assertTrue(resume["ok"], resume)
            self.assertTrue(finished.wait(5))

        detail = self.runtime.detail(run_id)
        self.assertEqual(detail["session"]["status"], "completed")
        self.assertIn("请补充迁移风险", [m["content"] for m in detail["messages"]])
        commands = agent_sessions.list_session_commands(run_id)
        self.assertEqual({item["status"] for item in commands}, {"completed"})
        self.assertEqual(
            {item["command_type"] for item in commands},
            {"append_instruction", "pause", "resume"},
        )
        self.assertGreaterEqual(len(adapter.handles), 3)


class HarnessDesktopFlowTest(_HarnessStoreCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtCore import QCoreApplication

        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_desktop_task_completion_followup_cancel_and_reopen(self) -> None:
        from PySide6.QtCore import QObject
        from personai.desktop.task_window import _TaskCanvasBridge
        from personai.test_agent_runtime import _FakeAdapter
        from personai.desktop.workspace_manager import WorkspaceManager

        adapter = _FakeAdapter()
        registry = RuntimeAdapterRegistry()
        registry.register(adapter)
        self.host = AgentHost(target_catalog=AgentTargetCatalog(), runtime_registry=registry)
        self.enterContext(patch("personai.agent.host._default_host", self.host))
        self.addCleanup(self.host.clear_runtime_bindings)
        manager = WorkspaceManager()
        window = QObject()
        bridge = _TaskCanvasBridge(manager, window)
        self.addCleanup(bridge._cleanup)
        created = json.loads(bridge.createTask("Review", "Check risks"))
        task_id = created["tasks"][0]["id"]
        started = json.loads(bridge.startTask(task_id))
        run_id = started["agentSessions"]["sessions"][0]["id"]
        self.assertEqual(started["assistant"]["id"], "pet")
        self.assertEqual(started["agentSessions"]["sessions"][0]["participants"][0]["id"], "pet")
        self.assertEqual(started["helpers"], [])
        self.assertEqual(started["agentTargets"][0]["assistantId"], "pet")
        self.assertEqual(started["workspace"]["artifacts"]["discussionTable"][0]["sessionId"], run_id)
        self.assertEqual(self.runtime.snapshot(run_id)["harnessSpec"]["strategy"], "single")
        busy = json.loads(bridge.continueSession(run_id, "More", "busy"))["result"]
        self.assertEqual(busy["reason"], "session_busy")
        adapter.handles[0].complete("First result")
        completed = json.loads(bridge.snapshot())
        self.assertEqual(completed["tasks"][0]["status"], "done")
        self.assertEqual(completed["workspace"]["artifacts"]["archive"][0]["sessionId"], run_id)
        detail = json.loads(bridge.sessionDetail(run_id))
        version = detail["paging"]["nextVersion"]
        response = json.loads(bridge.continueSession(run_id, "Add tests", "followup"))["result"]
        duplicate = json.loads(bridge.continueSession(run_id, "Add tests", "followup"))["result"]
        self.assertTrue(response["ok"])
        self.assertTrue(duplicate["execution"]["duplicate"])
        self.assertEqual(adapter.send_calls, 1)
        updates = json.loads(bridge.sessionUpdates(run_id, version, 100))
        self.assertIn("Add tests", [m["content"] for m in updates["messages"]])
        cancelled = json.loads(bridge.cancelSession(run_id))["result"]
        self.assertTrue(cancelled["ok"])
        self.assertTrue(adapter.handles[-1].cancelled)
        self.assertEqual(self.runtime.snapshot(run_id)["status"], "cancelled")
        bridge._cleanup()
        # A fresh host and bridge read the same durable records, with no cached state.
        self.enterContext(patch("personai.agent.host._default_host", AgentHost()))
        reopened = _TaskCanvasBridge(WorkspaceManager(), window)
        self.addCleanup(reopened._cleanup)
        archived = json.loads(reopened.sessionDetail(run_id))
        self.assertEqual(archived["session"]["status"], "cancelled")
        self.assertEqual(archived["harnessSpec"]["objective"], "Review\n\nCheck risks")
        self.assertIn("First result", [m["content"] for m in archived["messages"]])
        self.assertFalse(archived["cancellable"])


if __name__ == "__main__":
    unittest.main()
