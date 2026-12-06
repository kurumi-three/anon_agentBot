from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from personai.agent import sessions as agent_sessions
from personai.common.event_bus import get_event_bus


class AgentSessionsTest(unittest.TestCase):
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
        # Windows: create_session 会经 file_permissions 导入 tools.policy，
        # 那里的模块级 get_logger 会在本测试的数据目录里打开文件日志句柄；
        # 不先松开就删不掉临时目录（WinError 32）。
        from personai.common.log import close_file_handlers

        close_file_handlers()
        self._tmp.cleanup()

    def _create(self) -> dict:
        return agent_sessions.create_session(
            kind="discussion",
            title="API review",
            topic="Review the API",
            workspace_id="workspace-1",
            participants=[
                {"id": "architect", "name": "Architect", "providerId": "local-a"},
                {"id": "reviewer", "name": "Reviewer", "providerId": "local-b"},
            ],
        )

    def test_session_participants_and_events_roundtrip(self) -> None:
        session = self._create()

        loaded = agent_sessions.get_session(session["id"])
        self.assertEqual(loaded["status"], "running")
        self.assertEqual(loaded["workspace_id"], "workspace-1")
        participants = agent_sessions.list_participants(session["id"])
        self.assertEqual([item["id"] for item in participants], ["architect", "reviewer"])
        self.assertEqual(participants[1]["providerId"], "local-b")
        self.assertEqual(
            get_event_bus().recent(limit=1)[0]["type"], "agent.session.created"
        )

    def test_turn_messages_and_versions_roundtrip(self) -> None:
        session = self._create()
        turn = agent_sessions.start_turn(session["id"], "architect")
        first = agent_sessions.append_message(
            session["id"],
            role="moderator",
            kind="moderator",
            content="Check boundaries first",
        )
        second = agent_sessions.append_message(
            session["id"],
            role="assistant",
            kind="speaker",
            content="Found a compatibility risk",
            agent_id="architect",
            turn_id=turn["id"],
        )

        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual(
            [item["version"] for item in agent_sessions.list_messages(session["id"])],
            [1, 2],
        )
        self.assertEqual(
            [
                item["version"]
                for item in agent_sessions.list_messages(
                    session["id"], after_version=1
                )
            ],
            [2],
        )
        self.assertTrue(agent_sessions.finish_turn(turn["id"]))
        self.assertEqual(agent_sessions.get_turn(turn["id"])["status"], "completed")

    def test_finish_and_session_summary(self) -> None:
        session = self._create()
        agent_sessions.append_message(
            session["id"], role="moderator", kind="summary", content="Done"
        )
        self.assertTrue(agent_sessions.finish_session(session["id"], "completed"))

        summary = agent_sessions.session_summary(session["id"])
        self.assertEqual(summary["session"]["status"], "completed")
        self.assertEqual(summary["latestVersion"], 1)
        self.assertEqual(summary["messages"][0]["content"], "Done")
        self.assertEqual(
            agent_sessions.list_sessions(status="completed")[0]["id"], session["id"]
        )

    def test_session_commands_are_idempotent_claimable_and_versioned(self) -> None:
        session = self._create()

        command = agent_sessions.create_session_command(
            session["id"],
            "pause",
            client_submit_id="control-1",
            session_status="pausing",
        )
        duplicate = agent_sessions.create_session_command(
            session["id"],
            "pause",
            client_submit_id="control-1",
            session_status="pausing",
        )

        self.assertFalse(command["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["id"], command["id"])
        self.assertEqual(
            agent_sessions.get_session(session["id"])["status"],
            "pausing",
        )
        claimed = agent_sessions.claim_session_commands(session["id"])
        self.assertEqual([item["id"] for item in claimed], [command["id"]])
        self.assertEqual(claimed[0]["status"], "processing")
        self.assertEqual(agent_sessions.claim_session_commands(session["id"]), [])

        updated = agent_sessions.update_session_command(
            command["id"],
            status="completed",
            result={"status": "paused"},
        )

        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["result"], {"status": "paused"})
        self.assertTrue(updated["applied_at"])
        stats = agent_sessions.session_command_stats(session["id"])
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["completed"], 1)

    def test_runtime_identity_metadata_roundtrips(self) -> None:
        session = agent_sessions.create_session(
            kind="agent",
            title="Runtime",
            agent_target_id="target-1",
            runtime_kind="chat_api",
        )

        updated = agent_sessions.update_session_runtime(
            session["id"],
            provider_session_id="provider-session-1",
        )

        self.assertEqual(updated["agent_target_id"], "target-1")
        self.assertEqual(updated["runtime_kind"], "chat_api")
        self.assertEqual(updated["provider_session_id"], "provider-session-1")

    def test_parent_child_sessions_form_one_root_tree(self) -> None:
        root = self._create()
        parent_turn = agent_sessions.start_turn(root["id"], "architect")
        child = agent_sessions.create_session(
            kind="discussion-agent",
            title="Child",
            parent_session_id=root["id"],
            parent_turn_id=parent_turn["id"],
            handoff_id="handoff-1",
        )
        grandchild = agent_sessions.create_session(
            kind="agent-child",
            title="Grandchild",
            parent_session_id=child["id"],
        )

        self.assertEqual(root["root_session_id"], root["id"])
        self.assertEqual(child["parent_session_id"], root["id"])
        self.assertEqual(child["parent_turn_id"], parent_turn["id"])
        self.assertEqual(child["root_session_id"], root["id"])
        self.assertEqual(grandchild["root_session_id"], root["id"])
        self.assertEqual(
            [item["id"] for item in agent_sessions.list_child_sessions(root["id"])],
            [child["id"]],
        )
        self.assertEqual(
            [item["id"] for item in agent_sessions.list_related_sessions(root["id"])],
            [root["id"], child["id"], grandchild["id"]],
        )

    def test_handoff_is_idempotent_and_tracks_target_run(self) -> None:
        source = self._create()
        target = agent_sessions.create_session(
            kind="handoff",
            parent_session_id=source["id"],
        )
        target_turn = agent_sessions.start_turn(target["id"], "reviewer")
        first = agent_sessions.create_handoff(
            source["id"],
            "target-1",
            "Continue the review",
            client_submit_id="handoff-submit",
        )
        duplicate = agent_sessions.create_handoff(
            source["id"],
            "target-1",
            "Continue the review",
            client_submit_id="handoff-submit",
        )

        completed = agent_sessions.update_handoff(
            first["id"],
            status="completed",
            target_session_id=target["id"],
            target_turn_id=target_turn["id"],
        )

        self.assertEqual(duplicate["id"], first["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["target_session_id"], target["id"])
        self.assertTrue(completed["completed_at"])
        self.assertEqual(
            agent_sessions.list_handoffs(root_session_id=source["id"])[0]["id"],
            first["id"],
        )

    def test_shared_resources_are_root_scoped_and_idempotent(self) -> None:
        root = self._create()
        child = agent_sessions.create_session(
            kind="agent-child",
            parent_session_id=root["id"],
        )
        first = agent_sessions.share_resource(
            child["id"],
            kind="file",
            uri="E:/workspace/report.md",
            label="Report",
            metadata={"mime": "text/markdown"},
        )
        duplicate = agent_sessions.share_resource(
            root["id"],
            kind="file",
            uri="E:/workspace/report.md",
            label="Ignored duplicate",
        )

        resources = agent_sessions.list_shared_resources(session_id=root["id"])

        self.assertEqual(duplicate["id"], first["id"])
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]["root_session_id"], root["id"])
        self.assertEqual(resources[0]["owner_session_id"], child["id"])
        self.assertEqual(resources[0]["metadata"], {"mime": "text/markdown"})

    def test_existing_turn_table_is_migrated_for_submit_idempotency(self) -> None:
        db_path = Path(self._tmp.name) / "agent-sessions.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE agent_sessions (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    topic TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );
                CREATE TABLE agent_turns (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (session_id) REFERENCES agent_sessions(id)
                        ON DELETE CASCADE
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

        session = self._create()
        first = agent_sessions.start_turn(
            session["id"],
            "architect",
            client_submit_id="submit-existing-db",
        )
        duplicate = agent_sessions.start_turn(
            session["id"],
            "architect",
            client_submit_id="submit-existing-db",
        )

        self.assertEqual(first["id"], duplicate["id"])
        self.assertEqual(first["client_submit_id"], "submit-existing-db")
        self.assertEqual(len(agent_sessions.list_turns(session["id"])), 1)
        self.assertIn("agent_target_id", session)
        self.assertIn("runtime_kind", session)
        self.assertIn("provider_session_id", session)
        self.assertIn("parent_session_id", session)
        self.assertIn("parent_turn_id", session)
        self.assertEqual(session["root_session_id"], session["id"])
        self.assertIn("handoff_id", session)


if __name__ == "__main__":
    unittest.main()


class PruneOldSessionsTest(unittest.TestCase):
    """会话保留策略:只清过期终态,最近 keep_min 场与活跃会话永不碰。"""

    def setUp(self) -> None:
        import os
        import tempfile

        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        import os

        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        from personai.common.log import close_file_handlers

        close_file_handlers()
        self._tmp.cleanup()

    @staticmethod
    def _make_session(status: str, updated_at: str) -> str:
        from personai.agent import sessions as s

        session = s.create_session(kind="task", title="t", topic="t")
        sid = session["id"]
        with s._connect() as conn:
            conn.execute(
                "UPDATE agent_sessions SET status = ?, updated_at = ? WHERE id = ?",
                (status, updated_at, sid),
            )
        return sid

    def test_prunes_only_expired_terminal_sessions(self) -> None:
        from personai.agent import sessions as s

        old = "2020-01-01T00:00:00.000Z"
        fresh = "2099-01-01T00:00:00.000Z"
        expired_done = self._make_session("completed", old)
        expired_running = self._make_session("running", old)
        fresh_done = self._make_session("completed", fresh)

        removed = s.prune_old_sessions(keep_days=30, keep_min=1)

        self.assertEqual(removed, 1)
        remaining = {row["id"] for row in s.list_sessions(limit=50)}
        self.assertNotIn(expired_done, remaining)
        self.assertIn(expired_running, remaining, "运行中的永不清")
        self.assertIn(fresh_done, remaining)

    def test_keep_min_protects_recent_terminal_even_if_expired(self) -> None:
        from personai.agent import sessions as s

        old = "2020-01-01T00:00:00.000Z"
        older = "2019-01-01T00:00:00.000Z"
        newer_expired = self._make_session("completed", old)
        older_expired = self._make_session("failed", older)

        removed = s.prune_old_sessions(keep_days=30, keep_min=1)

        self.assertEqual(removed, 1)
        remaining = {row["id"] for row in s.list_sessions(limit=50)}
        self.assertIn(newer_expired, remaining, "最近 1 场终态被保护")
        self.assertNotIn(older_expired, remaining)

    def test_zero_days_disables(self) -> None:
        from personai.agent import sessions as s

        self._make_session("completed", "2020-01-01T00:00:00.000Z")
        self.assertEqual(s.prune_old_sessions(keep_days=0), 0)
        self.assertEqual(len(s.list_sessions(limit=50)), 1)

    def test_max_count_prunes_oldest_terminal_sessions_while_keeping_running(self) -> None:
        from personai.agent import sessions as s

        s1 = self._make_session("completed", "2099-01-01T00:00:00.000Z")
        s2 = self._make_session("completed", "2099-01-02T00:00:00.000Z")
        s3 = self._make_session("failed", "2099-01-03T00:00:00.000Z")
        s4 = self._make_session("completed", "2099-01-04T00:00:00.000Z")
        running = self._make_session("running", "2020-01-01T00:00:00.000Z")

        # Keep at most 2 terminal sessions even when keep_days=0 (age pruning off)
        removed = s.prune_old_sessions(keep_days=0, keep_min=1, max_count=2)

        self.assertEqual(removed, 2)
        remaining = {row["id"] for row in s.list_sessions(limit=50)}
        self.assertEqual(remaining, {s3, s4, running})
        self.assertNotIn(s1, remaining)
        self.assertNotIn(s2, remaining)
