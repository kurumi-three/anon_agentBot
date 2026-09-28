from __future__ import annotations

import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from personai.agent import sessions as agent_sessions
from personai.agent.harness import HarnessRuntime
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.loop import run_tool_loop, run_tool_loop_with_fallback
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolResult, ToolSpec


class LiveAssistantControlTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        self.enterContext(patch("personai.assistant_identity.build_task_prompt", return_value="Pet"))
        self.host = AgentHost()
        self.enterContext(patch("personai.agent.host._default_host", self.host))
        self.harness = HarnessRuntime()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.done = threading.Event()
        self.handle = None
        self.addCleanup(self.cleanup_runtime)

    def cleanup_runtime(self):
        if self.handle:
            self.handle.cancel()
        self.release.set()
        if self.handle:
            self.handle.wait(3)
        self.host.clear_runtime_bindings()

    def start(self, *, fail=False):
        def stream(messages, **kwargs):
            self.calls.append([dict(m) for m in messages])
            if len(self.calls) == 1:
                self.entered.set()
                if not self.release.wait(3):
                    raise RuntimeError("test release timed out")
                if fail:
                    raise RuntimeError("provider unavailable")
            return "old result" if len(self.calls) == 1 else "revised result"

        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(
            stream_fn=stream, resolve_default=lambda _: object(), tools_enabled=False,
        ), replace=True)
        result = self.host.start_agent(
            ASSISTANT_TARGET_ID, content="Organize docs", kind="task",
            events=RuntimeEvents(on_finished=lambda _: self.done.set()),
        )
        self.session_id = result["sessionId"]
        self.handle = self.host._runtime_binding(self.session_id).handle
        self.assertTrue(self.entered.wait(2))
        return result

    def send(self, command="", content="", submit_id=""):
        return self.harness.send(self.session_id, content, command_type=command,
                                 client_submit_id=submit_id)

    def wait_status(self, expected):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if agent_sessions.get_session(self.session_id)["status"] == expected:
                return
            threading.Event().wait(0.01)
        self.fail(f"session did not reach {expected}")

    def test_live_input_is_durable_deduplicated_and_used_before_completion(self):
        self.start()
        self.assertTrue(self.host.can_control_session(self.session_id))
        sent = self.send(content="Only user guides", submit_id="same-request")
        duplicate = self.send(content="Do not duplicate", submit_id="same-request")
        self.assertTrue(sent["ok"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(len(self.harness.inbox(self.session_id)), 1)
        self.release.set()
        self.assertTrue(self.done.wait(3))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1][-1], {"role": "user", "content": "Only user guides"})
        messages = agent_sessions.list_messages(self.session_id)
        self.assertEqual([m["content"] for m in messages if m["kind"] == "instruction"], ["Only user guides"])
        self.assertEqual([m["content"] for m in messages if m["kind"] == "response"], ["revised result"])
        self.assertEqual(agent_sessions.get_session_command(sent["commandId"])["status"], "completed")
        self.assertEqual(self.harness.inbox(self.session_id), [])

    def test_pause_keeps_input_pending_until_resume(self):
        self.start()
        self.assertTrue(self.send("pause")["ok"])
        self.wait_status("pausing")
        self.release.set()
        self.wait_status("paused")
        sent = self.send(content="Only the latest year")
        self.assertTrue(sent["ok"])
        self.assertFalse(self.done.wait(0.1))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(agent_sessions.get_session_command(sent["commandId"])["status"], "pending")
        self.assertTrue(self.send("resume")["ok"])
        self.assertTrue(self.done.wait(3))
        self.assertEqual(self.calls[1][-1]["content"], "Only the latest year")
        self.wait_status("completed")

    def test_cancel_while_paused_wakes_worker_and_cancels_unapplied_input(self):
        self.start()
        self.send("pause")
        self.release.set()
        self.wait_status("paused")
        sent = self.send(content="Pending requirement")
        self.assertTrue(self.harness.cancel(self.session_id)["ok"])
        self.assertTrue(self.handle.wait(2))
        self.wait_status("cancelled")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(agent_sessions.get_session_command(sent["commandId"])["status"], "cancelled")
        self.assertFalse(any(m["kind"] == "response" for m in agent_sessions.list_messages(self.session_id)))

    def test_resume_before_pause_boundary_does_not_get_stuck(self):
        self.start()
        self.send("pause")
        self.assertTrue(self.send("resume")["ok"])
        self.release.set()
        self.assertTrue(self.done.wait(3))
        self.wait_status("completed")
        self.assertEqual(self.harness.inbox(self.session_id), [])

    def test_provider_failure_marks_unconsumed_input_failed(self):
        self.start(fail=True)
        sent = self.send(content="Queued before failure")
        self.release.set()
        self.assertTrue(self.done.wait(3))
        self.wait_status("failed")
        command = agent_sessions.get_session_command(sent["commandId"])
        self.assertEqual(command["status"], "failed")
        self.assertEqual(command["error"], "runtime_failed")

    def test_late_pause_does_not_reopen_a_terminal_session(self):
        self.start()
        original = agent_sessions.create_session_command

        def complete_before_insert(*args, **kwargs):
            self.release.set()
            self.assertTrue(self.done.wait(3))
            return original(*args, **kwargs)

        with patch.object(agent_sessions, "create_session_command", side_effect=complete_before_insert):
            result = self.send("pause")
        self.assertFalse(result["ok"])
        self.wait_status("completed")
        self.assertIsNotNone(agent_sessions.get_session(self.session_id)["completed_at"])
        self.assertEqual(agent_sessions.get_session_command(result["commandId"])["status"], "failed")

    def test_replanning_and_retry_controls_are_not_offered_as_single_agent_features(self):
        self.start()
        self.assertEqual(self.send("reconverge")["reason"], "unsupported_command")
        self.assertEqual(agent_sessions.list_session_commands(self.session_id), [])

    def test_pause_during_approval_keeps_permission_gate_and_revises_before_execution(self):
        executed, calls, interactions = [], [], []
        waiting = threading.Event()
        registry = ToolRegistry()
        registry.register(ToolSpec(
            name="write", description="Test permission", parameters={},
            handler=lambda _: executed.append(True), requires_confirmation=True,
        ))
        self.enterContext(patch("personai.tools.registry.get_default_registry", return_value=registry))

        def complete(messages, **kwargs):
            calls.append(list(messages))
            if len(calls) == 1:
                return ChatCompletionResult(tool_calls=[ToolCall("c1", "write")])
            return ChatCompletionResult(content="Revised without writing")

        def interaction(event):
            if event.get("type") == "confirmation" and event.get("status") == "waiting":
                interactions.append(event)
                waiting.set()

        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(
            complete_fn=complete, stream_fn=lambda *_a, **_k: "unused",
            resolve_default=lambda _: object(), tools_enabled=True,
        ), replace=True)
        result = self.host.start_agent(
            ASSISTANT_TARGET_ID, content="Write files", kind="task",
            events=RuntimeEvents(on_interaction=interaction, on_finished=lambda _: self.done.set()),
        )
        self.session_id = result["sessionId"]
        self.handle = self.host._runtime_binding(self.session_id).handle
        self.assertTrue(waiting.wait(2))
        self.assertTrue(self.send("pause")["ok"])
        self.wait_status("paused")
        self.assertEqual(self.harness.snapshot(self.session_id)["phase"], "paused")
        sent = self.send(content="Do not write, report only")
        approved = self.host.respond_to_interaction(
            self.session_id, interactions[0]["interactionId"], "approve",
            client_submit_id="approve-while-paused",
        )
        self.assertTrue(approved["ok"])
        self.assertEqual(executed, [])
        self.assertTrue(self.send("resume")["ok"])
        self.assertTrue(self.done.wait(3))
        self.assertEqual(executed, [])
        self.assertEqual(calls[1][-1]["content"], "Do not write, report only")
        self.assertEqual(agent_sessions.get_session_command(sent["commandId"])["status"], "completed")


class ToolCheckpointTest(unittest.TestCase):
    def setup_loop(self, handler, *, confirmation=False):
        registry = ToolRegistry()
        registry.register(ToolSpec(name="write", description="test", parameters={},
                                   handler=handler, requires_confirmation=confirmation))
        self.pending = []

        def checkpoint():
            result, self.pending = self.pending, []
            return result

        return registry, checkpoint

    def instruction(self):
        self.pending.append({"role": "user", "content": "Do not modify files"})

    def test_new_requirement_during_model_request_discards_old_tool_plan(self):
        executed, seen = [], []
        registry, checkpoint = self.setup_loop(lambda _: executed.append(True))

        def complete(messages, **kwargs):
            seen.append(list(messages))
            if len(seen) == 1:
                self.instruction()
                return ChatCompletionResult(tool_calls=[ToolCall("c1", "write")])
            return ChatCompletionResult(content="Replanned")

        result = run_tool_loop([], registry=registry, complete_fn=complete, on_checkpoint=checkpoint)
        self.assertEqual(result, "Replanned")
        self.assertEqual(executed, [])
        self.assertEqual(seen[1][-1]["content"], "Do not modify files")

    def test_input_between_tools_skips_remaining_calls_with_valid_protocol(self):
        executed, seen = [], []

        def handler(_):
            executed.append(True)
            self.instruction()
            return ToolResult(ok=True, content="first tool completed")

        registry, checkpoint = self.setup_loop(handler)

        def complete(messages, **kwargs):
            seen.append(list(messages))
            if len(seen) == 1:
                return ChatCompletionResult(tool_calls=[ToolCall("c1", "write"), ToolCall("c2", "write")])
            return ChatCompletionResult(content="Stopped old plan")

        run_tool_loop([], registry=registry, complete_fn=complete, on_checkpoint=checkpoint)
        self.assertEqual(len(executed), 1)
        self.assertEqual([m["role"] for m in seen[1]], ["assistant", "tool", "tool", "user"])
        self.assertEqual(seen[1][2]["tool_call_id"], "c2")
        self.assertIn("Not executed", seen[1][2]["content"])

    def test_requirement_during_permission_wait_prevents_approved_old_action(self):
        executed, calls = [], []
        registry, checkpoint = self.setup_loop(lambda _: executed.append(True), confirmation=True)

        def complete(messages, **kwargs):
            calls.append(messages)
            return (ChatCompletionResult(tool_calls=[ToolCall("c1", "write")])
                    if len(calls) == 1 else ChatCompletionResult(content="Revised"))

        def approve(_):
            self.instruction()
            return {"decision": "approve"}

        run_tool_loop([], registry=registry, complete_fn=complete, on_checkpoint=checkpoint,
                      request_approval=approve)
        self.assertEqual(executed, [])
        self.assertEqual(calls[1][-1]["role"], "user")

    def test_tool_failure_fallback_preserves_new_requirement(self):
        registry, checkpoint = self.setup_loop(lambda _: None)
        seen = []

        def fail(*args, **kwargs):
            self.instruction()
            raise RuntimeError("tools unsupported")

        result = run_tool_loop_with_fallback(
            [{"role": "user", "content": "Initial"}], registry=registry,
            complete_fn=fail, stream_fn=None, plain_stream=lambda msgs: seen.extend(msgs) or "Fallback",
            max_rounds=3, on_checkpoint=checkpoint,
        )
        self.assertEqual(result, "Fallback")
        self.assertEqual([m["content"] for m in seen if m["role"] == "user"],
                         ["Initial", "Do not modify files"])
        self.assertIn("本次请求不提供工具", seen[-1]["content"])


if __name__ == "__main__":
    unittest.main()
