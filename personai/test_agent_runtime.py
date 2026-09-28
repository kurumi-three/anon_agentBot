from __future__ import annotations

import os
import tempfile
import threading
import unittest

from personai.agent import sessions as agent_sessions
from personai import members
from personai.agent.host import AgentHost
from personai.agent.runtime import (
    AgentTargetDisabled,
    RuntimeAdapterNotFound,
    RuntimeAdapterRegistry,
    RuntimeBusyError,
    RuntimeEvents,
    RuntimeLaunchError,
)
from personai.agent.targets import AgentTargetCatalog
from personai.event_bus import get_event_bus


class _FakeHandle:
    def __init__(self, events: RuntimeEvents, *, fail_start: bool = False) -> None:
        self.events = events
        self.fail_start = fail_start
        self.provider_session_id = "provider-session-fake"
        self.started = False
        self.finished = False
        self.cancelled = False

    def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("start exploded")
        self.started = True
        if self.events.on_started:
            self.events.on_started()

    def cancel(self) -> None:
        self.cancelled = True

    def is_alive(self) -> bool:
        return self.started and not self.finished and not self.cancelled

    def complete(self, text: str, *, duplicate_message: bool = False) -> None:
        self.finished = True
        if self.events.on_delta:
            self.events.on_delta("A")
            self.events.on_delta("B")
        if self.events.on_message:
            self.events.on_message(text)
            if duplicate_message:
                self.events.on_message(text)
        if self.events.on_finished:
            self.events.on_finished("completed")

    def fail(self, message: str) -> None:
        self.finished = True
        if self.events.on_error:
            self.events.on_error(message)
        if self.events.on_finished:
            self.events.on_finished("failed")


class _FakeAdapter:
    runtime_kind = "chat_api"

    def __init__(self, *, fail_create: bool = False, fail_start: bool = False) -> None:
        self.fail_create = fail_create
        self.fail_start = fail_start
        self.create_calls = 0
        self.send_calls = 0
        self.resume_calls = 0
        self.handles: list[_FakeHandle] = []

    def _make(self, events: RuntimeEvents) -> _FakeHandle:
        if self.fail_create:
            raise RuntimeError("create exploded")
        handle = _FakeHandle(events, fail_start=self.fail_start)
        self.handles.append(handle)
        return handle

    def create(self, _request, events: RuntimeEvents) -> _FakeHandle:
        self.create_calls += 1
        return self._make(events)

    def resume(self, _request, events: RuntimeEvents) -> _FakeHandle:
        self.resume_calls += 1
        return self._make(events)

    def send_input(self, _previous, _request, events: RuntimeEvents) -> _FakeHandle:
        self.send_calls += 1
        return self._make(events)

    def cancel(self, handle: _FakeHandle) -> None:
        handle.cancel()


class _StaticCatalog:
    def __init__(self, target: dict) -> None:
        self.target = target

    def list_targets(self):
        return [dict(self.target)]

    def get_target(self, target_id):
        return dict(self.target) if target_id == self.target["id"] else None

    def resolve_target_for_member(self, member_id):
        return dict(self.target) if member_id == self.target["memberId"] else None

    def set_target_enabled(self, _target_id, enabled):
        self.target["enabled"] = bool(enabled)
        return dict(self.target)


class AgentRuntimeHostTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        get_event_bus().clear_history()
        member = members.add_member("Runtime pet", "Executes tasks.")
        self.catalog = AgentTargetCatalog()
        self.target = self.catalog.resolve_target_for_member(member["id"])
        self.adapter = _FakeAdapter()
        registry = RuntimeAdapterRegistry()
        registry.register(self.adapter)
        self.host = AgentHost(
            target_catalog=self.catalog,
            runtime_registry=registry,
        )

    def tearDown(self) -> None:
        self.host.clear_runtime_bindings()
        get_event_bus().clear_history()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_host_selects_adapter_persists_identity_and_forwards_ordered_events(self) -> None:
        observed = []
        result = self.host.start_agent(
            self.target["id"],
            content="Build it",
            system_prompt="Be precise",
            workspace_id="task-1",
            events=RuntimeEvents(
                on_started=lambda: observed.append(("started", "")),
                on_delta=lambda text: observed.append(("delta", text)),
                on_message=lambda text: observed.append(("message", text)),
                on_finished=lambda status: observed.append(("finished", status)),
            ),
        )
        session = agent_sessions.get_session(result["sessionId"])

        self.assertEqual(self.adapter.create_calls, 1)
        self.assertTrue(result["runtimeStarted"])
        self.assertEqual(session["agent_target_id"], self.target["id"])
        self.assertEqual(session["runtime_kind"], "chat_api")
        self.assertEqual(session["provider_session_id"], "provider-session-fake")

        self.adapter.handles[0].complete("Done", duplicate_message=True)

        self.assertEqual(
            observed,
            [
                ("started", ""),
                ("delta", "A"),
                ("delta", "B"),
                ("message", "Done"),
                ("finished", "completed"),
            ],
        )
        messages = agent_sessions.list_messages(result["sessionId"])
        self.assertEqual(
            [item["content"] for item in messages],
            ["Be precise", "Build it", "Done"],
        )
        self.assertEqual(
            len([item for item in messages if item["role"] == "assistant"]),
            1,
        )
        self.assertEqual(
            agent_sessions.get_session(result["sessionId"])["status"],
            "completed",
        )

    def test_same_submit_id_returns_original_turn_without_second_runtime(self) -> None:
        first = self.host.start_agent(
            self.target["id"],
            content="Idempotent work",
            client_submit_id="submit-1",
        )

        duplicate = self.host.send_input(
            first["sessionId"],
            "Idempotent work",
            client_submit_id="submit-1",
        )

        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["turnId"], first["turnId"])
        self.assertEqual(self.adapter.create_calls, 1)
        self.assertEqual(self.adapter.send_calls, 0)
        self.assertEqual(len(agent_sessions.list_turns(first["sessionId"])), 1)

    def test_concurrent_same_submit_id_launches_only_one_runtime(self) -> None:
        initial = self.host.start_agent(self.target["id"], content="Initial")
        self.adapter.handles[0].complete("Initial result")
        barrier = threading.Barrier(3)
        results = []
        errors = []

        def submit() -> None:
            barrier.wait()
            try:
                results.append(
                    self.host.send_input(
                        initial["sessionId"],
                        "Concurrent retry",
                        client_submit_id="concurrent-submit",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(2.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(self.adapter.send_calls, 1)
        self.assertEqual(
            len(
                [
                    turn
                    for turn in agent_sessions.list_turns(initial["sessionId"])
                    if turn["client_submit_id"] == "concurrent-submit"
                ]
            ),
            1,
        )
        self.assertEqual(sorted(item["duplicate"] for item in results), [False, True])

    def test_disabled_target_cannot_start(self) -> None:
        self.catalog.set_target_enabled(self.target["id"], False)

        with self.assertRaises(AgentTargetDisabled):
            self.host.start_agent(self.target["id"], content="Do not start")

        self.assertEqual(self.adapter.create_calls, 0)
        self.assertEqual(agent_sessions.list_sessions(), [])

    def test_adapter_creation_and_handle_start_failures_settle_turn_failed(self) -> None:
        for fail_create, fail_start, expected in (
            (True, False, "create exploded"),
            (False, True, "start exploded"),
        ):
            with self.subTest(expected=expected):
                adapter = _FakeAdapter(
                    fail_create=fail_create,
                    fail_start=fail_start,
                )
                registry = RuntimeAdapterRegistry()
                registry.register(adapter)
                host = AgentHost(
                    target_catalog=self.catalog,
                    runtime_registry=registry,
                )
                with self.assertRaisesRegex(RuntimeLaunchError, expected) as raised:
                    host.start_agent(self.target["id"], content=expected)
                self.assertEqual(
                    agent_sessions.get_turn(raised.exception.turn_id)["status"],
                    "failed",
                )
                self.assertEqual(
                    agent_sessions.get_session(raised.exception.session_id)["status"],
                    "failed",
                )
                host.clear_runtime_bindings()

    def test_precise_cancel_and_late_old_events_cannot_overwrite_new_turn(self) -> None:
        first = self.host.start_agent(self.target["id"], content="First")
        old_handle = self.adapter.handles[0]

        cancelled = self.host.cancel_turn(first["turnId"])
        self.assertTrue(cancelled["ok"])
        self.assertTrue(old_handle.cancelled)
        self.assertEqual(
            agent_sessions.get_turn(first["turnId"])["status"],
            "cancelled",
        )

        second = self.host.send_input(first["sessionId"], "Second")
        new_handle = self.adapter.handles[1]
        old_handle.complete("stale result")

        self.assertEqual(
            agent_sessions.get_session(first["sessionId"])["status"],
            "running",
        )
        new_handle.complete("fresh result")

        assistant_messages = [
            item["content"]
            for item in agent_sessions.list_messages(first["sessionId"])
            if item["role"] == "assistant"
        ]
        self.assertEqual(assistant_messages, ["fresh result"])
        self.assertEqual(
            agent_sessions.get_turn(second["turnId"])["status"],
            "completed",
        )

    def test_resume_reuses_active_turn_after_runtime_binding_is_lost(self) -> None:
        first = self.host.start_agent(self.target["id"], content="Resume me")
        self.host.clear_runtime_bindings()

        resumed = self.host.resume_session(first["sessionId"])

        self.assertEqual(resumed["turnId"], first["turnId"])
        self.assertEqual(self.adapter.resume_calls, 1)
        self.adapter.handles[-1].complete("Resumed result")
        self.assertEqual(
            agent_sessions.get_turn(first["turnId"])["status"],
            "completed",
        )

    def test_child_agent_links_parent_turn_and_wait_returns_response(self) -> None:
        parent = self.host.create_session(
            kind="discussion",
            title="Parent",
            participants=[
                {
                    "id": self.target["memberId"],
                    "name": self.target["name"],
                }
            ],
        )
        parent_turn = self.host.start_turn(parent["id"], self.target["memberId"])
        child = self.host.start_agent(
            self.target["id"],
            content="Child work",
            parent_session_id=parent["id"],
            parent_turn_id=parent_turn["id"],
            kind="discussion-agent",
        )
        child_session = agent_sessions.get_session(child["sessionId"])

        self.assertEqual(child_session["parent_session_id"], parent["id"])
        self.assertEqual(child_session["parent_turn_id"], parent_turn["id"])
        self.assertEqual(child_session["root_session_id"], parent["id"])

        self.adapter.handles[-1].complete("Child result")
        waited = self.host.wait_for_turn(child["turnId"], timeout=0)

        self.assertTrue(waited["ok"])
        self.assertEqual(waited["response"], "Child result")

    def test_handoff_persists_target_run_resources_and_is_idempotent(self) -> None:
        source_run = self.host.start_agent(self.target["id"], content="Source work")
        self.adapter.handles[0].complete("Source result")

        handoff = self.host.handoff_agent(
            source_run["sessionId"],
            self.target["id"],
            "Continue with the report",
            resources=[
                {
                    "kind": "file",
                    "uri": "E:/workspace/report.md",
                    "label": "Report",
                }
            ],
            client_submit_id="handoff-submit-1",
        )
        handoff_record = agent_sessions.get_handoff(handoff["handoffId"])
        target_session = agent_sessions.get_session(handoff["sessionId"])

        self.assertEqual(handoff_record["status"], "running")
        self.assertIn("Source result", handoff_record["context"])
        self.assertEqual(target_session["parent_session_id"], source_run["sessionId"])
        self.assertEqual(target_session["root_session_id"], source_run["sessionId"])
        self.assertEqual(target_session["handoff_id"], handoff["handoffId"])
        peers = self.host.list_active_peers(source_run["sessionId"])
        self.assertEqual([item["id"] for item in peers["sessions"]], [handoff["sessionId"]])
        self.assertEqual(len(peers["handoffs"]), 1)
        self.assertEqual(peers["resources"][0]["uri"], "E:/workspace/report.md")

        self.adapter.handles[-1].complete("Handoff result")
        completed = agent_sessions.get_handoff(handoff["handoffId"])
        duplicate = self.host.handoff_agent(
            source_run["sessionId"],
            self.target["id"],
            "Continue with the report",
            client_submit_id="handoff-submit-1",
        )

        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["target_turn_id"], handoff["turnId"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["handoffId"], handoff["handoffId"])
        self.assertEqual(self.adapter.create_calls, 2)

    def test_concurrent_handoff_submit_id_starts_one_target_runtime(self) -> None:
        source = self.host.start_agent(self.target["id"], content="Source")
        self.adapter.handles[0].complete("Source result")
        barrier = threading.Barrier(3)
        results = []
        errors = []

        def submit() -> None:
            barrier.wait()
            try:
                results.append(
                    self.host.handoff_agent(
                        source["sessionId"],
                        self.target["id"],
                        "Continue",
                        client_submit_id="concurrent-handoff",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(2.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(item["duplicate"] for item in results), [False, True])
        self.assertEqual(self.adapter.create_calls, 2)
        self.assertEqual(
            len(
                agent_sessions.list_handoffs(
                    source_session_id=source["sessionId"]
                )
            ),
            1,
        )

    def test_cancelling_handoff_target_updates_handoff_status(self) -> None:
        source = self.host.start_agent(self.target["id"], content="Source")
        self.adapter.handles[0].complete("Source result")
        handoff = self.host.handoff_agent(
            source["sessionId"],
            self.target["id"],
            "Cancelable handoff",
        )

        cancelled = self.host.cancel_turn(handoff["turnId"])

        self.assertTrue(cancelled["ok"])
        self.assertEqual(
            agent_sessions.get_handoff(handoff["handoffId"])["status"],
            "cancelled",
        )

    def test_wait_for_live_turn_can_time_out_without_cancelling_it(self) -> None:
        running = self.host.start_agent(self.target["id"], content="Long work")

        snapshot = self.host.wait_for_turn(running["turnId"], timeout=0)

        self.assertFalse(snapshot["ok"])
        self.assertEqual(snapshot["reason"], "timeout")
        self.assertEqual(snapshot["status"], "running")
        self.assertTrue(self.host.has_runtime(running["sessionId"]))

    def test_new_input_while_another_turn_is_live_is_rejected(self) -> None:
        running = self.host.start_agent(self.target["id"], content="Still running")

        with self.assertRaises(RuntimeBusyError):
            self.host.send_input(running["sessionId"], "Interrupt it")

        self.assertEqual(self.adapter.send_calls, 0)

    def test_unknown_runtime_kind_fails_before_session_creation(self) -> None:
        target = dict(self.target)
        target["runtimeKind"] = "missing-runtime"
        registry = RuntimeAdapterRegistry()
        host = AgentHost(
            target_catalog=_StaticCatalog(target),
            runtime_registry=registry,
        )

        with self.assertRaises(RuntimeAdapterNotFound):
            host.start_agent(target["id"], content="Cannot run")

        self.assertEqual(agent_sessions.list_sessions(), [])


class RuntimeAdapterRegistryTest(unittest.TestCase):
    def test_registry_rejects_duplicate_and_reports_unknown_kind(self) -> None:
        registry = RuntimeAdapterRegistry()
        adapter = _FakeAdapter()
        registry.register(adapter)

        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(_FakeAdapter())
        with self.assertRaises(RuntimeAdapterNotFound):
            registry.require("missing")

        self.assertEqual(registry.list_runtime_kinds(), ["chat_api"])


if __name__ == "__main__":
    unittest.main()
