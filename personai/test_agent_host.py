from __future__ import annotations

import os
import tempfile
import unittest

from personai.agent import sessions as agent_sessions
from personai.agent.host import AgentHost
from personai.event_bus import get_event_bus


class AgentHostTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        get_event_bus().clear_history()
        self.host = AgentHost()

    def tearDown(self) -> None:
        self.host.clear_runtime_bindings()
        get_event_bus().clear_history()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def _create(self, title: str = "Host task") -> dict:
        return self.host.create_session(
            kind="discussion",
            title=title,
            topic=title,
            workspace_id="workspace-1",
            participants=[
                {"id": "architect", "name": "Architect", "providerId": "local"}
            ],
        )

    def test_create_with_initial_content_and_idempotent_turn(self) -> None:
        session = self.host.create_session(
            kind="discussion",
            title="Initial",
            topic="Initial",
            initial_content="Review the architecture",
            initial_agent_id="architect",
            client_submit_id="submit-1",
        )

        turns = agent_sessions.list_turns(session["id"])
        messages = agent_sessions.list_messages(session["id"])

        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["client_submit_id"], "submit-1")
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[0]["kind"], "prompt")
        self.assertEqual(messages[0]["turn_id"], turns[0]["id"])

        duplicate = self.host.start_turn(
            session["id"],
            "architect",
            client_submit_id="submit-1",
        )
        self.assertEqual(duplicate["id"], turns[0]["id"])
        self.assertEqual(len(agent_sessions.list_turns(session["id"])), 1)

    def test_cancel_routes_to_runtime_and_reports_active_turns(self) -> None:
        session = self._create()
        turn = self.host.start_turn(session["id"], "architect")
        cancelled = []
        self.host.register_runtime(
            session["id"],
            cancel=lambda: cancelled.append(session["id"]),
        )

        result = self.host.cancel_session(session["id"])

        self.assertTrue(result["ok"])
        self.assertEqual(cancelled, [session["id"]])
        self.assertEqual(result["turnIds"], [turn["id"]])
        self.assertFalse(self.host.has_runtime(session["id"]))
        event = get_event_bus().recent(limit=1)[0]
        self.assertEqual(event["type"], "agent.session.cancel_requested")
        self.assertEqual(event["payload"]["turnIds"], [turn["id"]])

    def test_old_unregister_does_not_remove_replacement_runtime(self) -> None:
        session = self._create()
        calls = []
        release_old = self.host.register_runtime(
            session["id"],
            cancel=lambda: calls.append("old"),
        )
        self.host.register_runtime(
            session["id"],
            cancel=lambda: calls.append("new"),
        )

        release_old()
        result = self.host.cancel_session(session["id"])

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["new"])

    def test_control_routes_to_live_runtime_binding(self) -> None:
        session = self._create()
        received = []
        self.host.register_runtime(
            session["id"],
            cancel=lambda: None,
            control=lambda command: received.append(command),
        )
        command = {"id": "command-1", "command_type": "pause"}

        result = self.host.control_session(session["id"], command)

        self.assertTrue(result["ok"])
        self.assertTrue(self.host.can_control_session(session["id"]))
        self.assertEqual(received, [command])
        self.assertEqual(
            get_event_bus().recent(limit=1)[0]["type"],
            "agent.session.control_dispatched",
        )

    def test_paused_session_can_be_cancelled(self) -> None:
        session = self._create()
        cancelled = []
        agent_sessions.set_session_status(session["id"], "paused")
        self.host.register_runtime(
            session["id"],
            cancel=lambda: cancelled.append(session["id"]),
        )

        result = self.host.cancel_session(session["id"])

        self.assertTrue(result["ok"])
        self.assertEqual(cancelled, [session["id"]])

    def test_recover_settles_stale_but_keeps_live_runtime(self) -> None:
        stale = self._create("Stale")
        stale_turn = self.host.start_turn(stale["id"], "architect")
        live = self._create("Live")
        self.host.start_turn(live["id"], "architect")
        release_live = self.host.register_runtime(live["id"], cancel=lambda: None)
        try:
            result = self.host.recover()
        finally:
            release_live()

        self.assertEqual(
            [item["sessionId"] for item in result["recovered"]],
            [stale["id"]],
        )
        self.assertEqual(result["skippedSessionIds"], [live["id"]])
        self.assertEqual(agent_sessions.get_session(stale["id"])["status"], "failed")
        self.assertEqual(
            agent_sessions.get_turn(stale_turn["id"])["status"],
            "interrupted",
        )
        self.assertEqual(agent_sessions.get_session(live["id"])["status"], "running")
        self.assertEqual(
            get_event_bus().recent(limit=1)[0]["type"],
            "agent.host.recovered",
        )

    def test_recover_fails_paused_commands_without_controller(self) -> None:
        session = self._create("Paused")
        command = agent_sessions.create_session_command(
            session["id"],
            "resume",
            client_submit_id="resume-1",
            session_status="paused",
        )

        result = self.host.recover()

        self.assertEqual(
            [item["sessionId"] for item in result["recovered"]],
            [session["id"]],
        )
        self.assertEqual(
            agent_sessions.get_session_command(command["id"])["status"],
            "failed",
        )

    def test_runtime_registration_requires_durable_session(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown agent session"):
            self.host.register_runtime("missing", cancel=lambda: None)

    def test_startup_recovery_preserves_history_and_is_idempotent(self) -> None:
        session = self.host.create_session(kind="casual", title="Office chat", topic="chat")
        turn = self.host.start_turn(session["id"], "architect")
        self.host.append_message(session["id"], role="assistant", kind="speaker", content="keep this")
        agent_sessions.set_session_status(session["id"], "paused")
        result = self.host.recover(stale_session_status="interrupted", local_only=True)
        self.assertEqual(len(result["recovered"]), 1)
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "interrupted")
        self.assertEqual(agent_sessions.get_turn(turn["id"])["status"], "interrupted")
        messages = agent_sessions.list_messages(session["id"])
        self.assertEqual(messages[0]["content"], "keep this")
        self.assertEqual(messages[-1]["kind"], "lifecycle")
        self.assertEqual(self.host.recover(stale_session_status="interrupted", local_only=True)["recovered"], [])
        self.assertEqual(agent_sessions.list_messages(session["id"]), messages)

    def test_startup_skips_unknown_runtime_and_its_parent(self) -> None:
        parent = self._create("External parent")
        child = self.host.create_session(kind="agent-child", title="External", topic="external",
                                         parent_session_id=parent["id"], runtime_kind="remote_custom")
        result = self.host.recover(stale_session_status="interrupted", local_only=True)
        self.assertEqual(result["recovered"], [])
        self.assertEqual(set(result["skippedSessionIds"]), {parent["id"], child["id"]})

    def test_live_child_protects_unbound_parent(self) -> None:
        parent = self._create("Parent")
        child = self.host.create_session(kind="agent-child", title="Child", topic="child",
                                         parent_session_id=parent["id"], runtime_kind="chat_api")
        self.host.register_runtime(child["id"], cancel=lambda: None)
        self.assertEqual(self.host.recover(stale_session_status="interrupted", local_only=True)["recovered"], [])

    def test_recovery_includes_hidden_records(self) -> None:
        session = self._create("Hidden")
        with agent_sessions._connect() as conn:
            conn.execute("UPDATE agent_sessions SET archived_at = 'hidden' WHERE id = ?", (session["id"],))
        self.host.recover(stale_session_status="interrupted", local_only=True)
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "interrupted")

    def test_recovery_candidate_query_has_no_ui_page_limit(self) -> None:
        session = self._create("Template")
        with agent_sessions._connect() as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(agent_sessions)")]
            names = ", ".join(columns)
            values = ", ".join("?" if name == "id" else name for name in columns)
            for index in range(501):
                conn.execute(f"INSERT INTO agent_sessions ({names}) SELECT {values} FROM agent_sessions WHERE id = ?",
                             (f"extra-{index}", session["id"]))
        self.assertEqual(len(agent_sessions.list_recovery_candidates()), 502)

    def test_pending_interaction_can_be_responded_to_idempotently(self) -> None:
        session = self._create()
        responses = []
        self.host.register_runtime(
            session["id"],
            cancel=lambda: None,
            respond_interaction=lambda interaction_id, decision, content: responses.append(
                (interaction_id, decision, content)
            ),
        )
        self.host._track_runtime_interaction(
            {
                "type": "confirmation",
                "status": "waiting",
                "interactionId": "confirm-1",
                "title": "Apply change?",
                "action": {"name": "write_change"},
            },
            session_id=session["id"],
            turn_id="turn-1",
            target_id="target-1",
            parent_session_id="",
            root_session_id=session["id"],
        )

        pending = self.host.list_pending_interactions(root_session_id=session["id"])
        self.assertEqual([item["interactionId"] for item in pending], ["confirm-1"])
        result = self.host.respond_to_interaction(
            session["id"],
            "confirm-1",
            "revise",
            content="use another path",
            client_submit_id="response-1",
        )
        duplicate = self.host.respond_to_interaction(
            session["id"],
            "confirm-1",
            "revise",
            content="use another path",
            client_submit_id="response-1",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(duplicate["reason"], "duplicate")
        self.assertEqual(responses, [("confirm-1", "revise", "use another path")])
        messages = agent_sessions.list_messages(session["id"])
        self.assertEqual(messages[-1]["kind"], "interaction_response")
        self.assertIn("use another path", messages[-1]["content"])


if __name__ == "__main__":
    unittest.main()
