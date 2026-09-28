from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from personai.agent import session_service as agent_session_service, sessions as agent_sessions
from personai.event_bus import get_event_bus


class WorkspaceProjectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        get_event_bus().clear_history()

    def tearDown(self) -> None:
        get_event_bus().clear_history()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def _create(self, title: str) -> dict:
        return agent_sessions.create_session(
            kind="discussion",
            title=title,
            topic=title,
            participants=[{"id": "coder", "name": "Coder", "providerId": "local"}],
        )

    def test_workspace_snapshot_projects_table_archive_and_attention(self) -> None:
        active = self._create("Active")
        completed = self._create("Completed")
        agent_sessions.append_message(
            active["id"],
            role="assistant",
            kind="speaker",
            content="latest answer",
        )
        agent_sessions.finish_session(completed["id"], "completed")

        snapshot = agent_session_service.workspace_snapshot()

        self.assertEqual(snapshot["schemaVersion"], 1)
        self.assertEqual(snapshot["facts"]["runningCount"], 1)
        self.assertEqual(snapshot["facts"]["sessionCount"], 2)
        self.assertEqual(
            [item["sessionId"] for item in snapshot["artifacts"]["discussionTable"]],
            [active["id"]],
        )
        archive = snapshot["artifacts"]["archive"]
        self.assertEqual([item["sessionId"] for item in archive], [completed["id"]])
        self.assertEqual(archive[0]["status"], "completed")
        self.assertEqual(
            snapshot["artifacts"]["discussionTable"][0]["latestPreview"],
            "latest answer",
        )

    def test_workspace_events_translate_source_event_and_invalidate_artifacts(self) -> None:
        session = self._create("Events")
        received: list[dict] = []
        unsubscribe = agent_session_service.subscribe_workspace_events(received.append)
        try:
            agent_sessions.append_message(
                session["id"],
                role="assistant",
                kind="speaker",
                content="hello",
            )
        finally:
            unsubscribe()

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["type"], "workspace.message.created")
        self.assertEqual(received[0]["payload"]["sourceEventType"], "agent.message.created")
        self.assertEqual(
            received[0]["payload"]["invalidatedArtifacts"],
            [f"discussion_table:{session['id']}"],
        )

    def test_dispatch_session_command_normalizes_aliases(self) -> None:
        session = self._create("Commands")
        result = agent_session_service.dispatch_session_command(
            session["id"],
            "append_requirement",
            content="请补充边界条件",
            client_submit_id="workspace-command-1",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["commandType"], "append_instruction")
        self.assertEqual(result["reason"], "controller_unavailable")

    def test_unknown_workspace_command_is_rejected(self) -> None:
        result = agent_session_service.dispatch_session_command("missing", "teleport")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "unknown_command")

    def test_version_changes_for_other_session_and_status_without_new_message(self) -> None:
        first = self._create("Long")
        second = self._create("Short")
        for _ in range(3):
            agent_sessions.append_message(first["id"], role="assistant", kind="speaker", content="long")
        before = agent_session_service.workspace_snapshot()
        self.assertEqual(before["version"], agent_session_service.workspace_snapshot()["version"])
        agent_sessions.append_message(second["id"], role="assistant", kind="speaker", content="new")
        changed = agent_session_service.workspace_snapshot()
        self.assertNotEqual(before["version"], changed["version"])
        agent_sessions.finish_session(second["id"], "failed")
        finished = agent_session_service.workspace_snapshot()
        self.assertNotEqual(changed["version"], finished["version"])
        self.assertIn(second["id"], [
            item["sessionId"] for item in finished["artifacts"]["archive"]
        ])
        self.assertIn("failed", next(
            item["reasons"] for item in finished["artifacts"]["attention"]
            if item["sessionId"] == second["id"]
        ))

    def test_projection_reuses_loaded_cards(self) -> None:
        self._create("Loaded")
        cards = agent_session_service.list_session_cards()
        with patch.object(agent_session_service, "list_session_cards", side_effect=AssertionError):
            snapshot = agent_session_service.project_workspace(cards)
        self.assertEqual(snapshot["facts"]["sessionCount"], 1)


if __name__ == "__main__":
    unittest.main()
