from __future__ import annotations

import os
import tempfile
import unittest

from personai.agent import (
    collaboration_control as control_service,
    session_service as agent_session_service,
    sessions as agent_sessions,
)
from personai.agent.host import get_agent_host
from personai.event_bus import get_event_bus


class AgentDiscussionControlServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.host = get_agent_host()
        self.host.clear_runtime_bindings()
        get_event_bus().clear_history()
        self.session = agent_sessions.create_session(
            kind="discussion",
            title="Control discussion",
            topic="Control discussion",
            participants=[
                {"id": "coder", "name": "Coder", "providerId": "local"},
                {"id": "reviewer", "name": "Reviewer", "providerId": "local"},
            ],
        )

    def tearDown(self) -> None:
        self.host.clear_runtime_bindings()
        get_event_bus().clear_history()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_append_instruction_is_durable_and_idempotent(self) -> None:
        received = []
        self.host.register_runtime(
            self.session["id"],
            cancel=lambda: None,
            control=lambda command: received.append(command),
        )

        first = control_service.append_instruction(
            self.session["id"],
            "请让 Coder 补充迁移风险",
            target="coder",
            client_submit_id="instruction-1",
        )
        duplicate = control_service.append_instruction(
            self.session["id"],
            "不会重复写入",
            target="coder",
            client_submit_id="instruction-1",
        )

        self.assertTrue(first["ok"])
        self.assertEqual(first["reason"], "instruction_queued")
        self.assertTrue(duplicate["ok"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(first["commandId"], duplicate["commandId"])
        self.assertEqual(len(received), 1)
        commands = control_service.list_commands(self.session["id"])
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]["content"], "请让 Coder 补充迁移风险")
        detail = agent_session_service.get_session_detail(self.session["id"])
        self.assertEqual(detail["counts"]["commands"], 1)
        self.assertEqual(detail["commands"][0]["id"], first["commandId"])

    def test_pause_resume_retry_and_reconverge_have_stable_contracts(self) -> None:
        received = []
        self.host.register_runtime(
            self.session["id"],
            cancel=lambda: None,
            control=lambda command: received.append(command),
        )

        paused = control_service.pause_session(
            self.session["id"],
            client_submit_id="pause-1",
        )
        self.assertTrue(paused["ok"])
        self.assertEqual(
            agent_sessions.get_session(self.session["id"])["status"],
            "pausing",
        )
        agent_sessions.set_session_status(self.session["id"], "paused")

        resumed = control_service.resume_session(
            self.session["id"],
            client_submit_id="resume-1",
        )
        retried = control_service.retry_agent(
            self.session["id"],
            "reviewer",
            client_submit_id="retry-1",
        )
        reconverged = control_service.reconverge_session(
            self.session["id"],
            client_submit_id="reconverge-1",
        )

        self.assertEqual(resumed["reason"], "resume_requested")
        self.assertEqual(retried["reason"], "retry_queued")
        self.assertEqual(reconverged["reason"], "reconverge_queued")
        self.assertEqual(
            [item["command_type"] for item in received],
            ["pause", "resume", "retry_agent", "reconverge"],
        )

    def test_unavailable_controller_fails_command_and_restores_status(self) -> None:
        result = control_service.pause_session(
            self.session["id"],
            client_submit_id="pause-missing-controller",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "controller_unavailable")
        self.assertEqual(
            agent_sessions.get_session(self.session["id"])["status"],
            "running",
        )
        command = agent_sessions.get_session_command(result["commandId"])
        self.assertEqual(command["status"], "failed")
        self.assertEqual(command["error"], "controller_unavailable")

    def test_delegation_root_session_accepts_discussion_controls(self) -> None:
        delegated = agent_sessions.create_session(
            kind="delegation",
            title="Controlled delegation",
            topic="Controlled delegation",
            participants=[
                {"id": "coder", "name": "Coder", "providerId": "local"},
            ],
        )
        received = []
        self.host.register_runtime(
            delegated["id"],
            cancel=lambda: None,
            control=lambda command: received.append(command),
        )

        result = control_service.append_instruction(
            delegated["id"],
            "补充回滚方案",
            target="coder",
            client_submit_id="delegation-instruction",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "instruction_queued")
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["command_type"], "append_instruction")

    def test_validation_rejects_wrong_target_type_and_terminal_session(self) -> None:
        self.host.register_runtime(
            self.session["id"],
            cancel=lambda: None,
            control=lambda _command: None,
        )
        missing_target = control_service.append_instruction(
            self.session["id"],
            "补充",
            target="missing",
            client_submit_id="missing-target",
        )
        missing_agent = control_service.retry_agent(
            self.session["id"],
            "missing",
            client_submit_id="missing-agent",
        )
        agent_sessions.finish_session(self.session["id"], "completed")
        terminal = control_service.reconverge_session(
            self.session["id"],
            client_submit_id="terminal",
        )
        child = agent_sessions.create_session(
            kind="discussion-agent",
            parent_session_id=self.session["id"],
        )
        unsupported = control_service.pause_session(
            child["id"],
            client_submit_id="child-pause",
        )

        self.assertEqual(missing_target["reason"], "target_not_found")
        self.assertEqual(missing_agent["reason"], "agent_not_found")
        self.assertEqual(terminal["reason"], "session_not_active")
        self.assertEqual(unsupported["reason"], "unsupported_session_type")


if __name__ == "__main__":
    unittest.main()
