from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from personai.agent import session_service as agent_session_service, sessions as agent_sessions
from personai.event_bus import get_event_bus
from personai.agent.runtime import RuntimeBusyError


class AgentSessionServiceTest(unittest.TestCase):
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

    def _create(self, topic: str, kind: str = "discussion") -> dict:
        return agent_sessions.create_session(
            kind=kind,
            title=topic,
            topic=topic,
            participants=[
                {"id": "coder", "name": "Coder", "providerId": "local"}
            ],
        )

    def test_list_cards_enriches_and_filters_sessions(self) -> None:
        first = self._create("First")
        second = self._create("Second", kind="delegation")
        agent_sessions.append_message(
            first["id"], role="assistant", kind="speaker", content="One"
        )
        agent_sessions.finish_session(first["id"], "completed")

        cards = agent_session_service.list_session_cards(status="completed")

        self.assertEqual([item["id"] for item in cards], [first["id"]])
        self.assertEqual(cards[0]["participantCount"], 1)
        self.assertEqual(cards[0]["messageCount"], 1)
        self.assertEqual(cards[0]["latestVersion"], 1)
        self.assertEqual(
            agent_session_service.list_session_cards(kind="delegation")[0]["id"],
            second["id"],
        )

    def test_detail_and_updates_page_by_message_version(self) -> None:
        session = self._create("Paging")
        turn = agent_sessions.start_turn(session["id"], "coder")
        for content in ("One", "Two", "Three"):
            agent_sessions.append_message(
                session["id"],
                role="assistant",
                kind="speaker",
                content=content,
                agent_id="coder",
                turn_id=turn["id"],
            )
        agent_sessions.finish_turn(turn["id"])

        detail = agent_session_service.get_session_detail(
            session["id"], message_limit=2
        )
        self.assertEqual(
            [item["content"] for item in detail["messages"]], ["One", "Two"]
        )
        self.assertEqual(detail["paging"]["nextVersion"], 2)
        self.assertEqual(detail["paging"]["latestVersion"], 3)
        self.assertTrue(detail["paging"]["hasMore"])
        self.assertEqual(detail["counts"]["turns"], 1)

        updates = agent_session_service.get_session_updates(
            session["id"], after_version=2
        )
        self.assertEqual([item["content"] for item in updates["messages"]], ["Three"])
        self.assertEqual(updates["nextVersion"], 3)
        self.assertFalse(updates["hasMore"])

    def test_snapshot_has_exact_status_and_kind_counts(self) -> None:
        completed = self._create("Completed")
        self._create("Running", kind="delegation")
        failed = self._create("Failed")
        agent_sessions.finish_session(completed["id"], "completed")
        agent_sessions.finish_session(failed["id"], "failed")

        snapshot = agent_session_service.session_snapshot(recent_limit=2)

        self.assertEqual(snapshot["counts"]["total"], 3)
        self.assertEqual(snapshot["counts"]["running"], 1)
        self.assertEqual(snapshot["counts"]["completed"], 1)
        self.assertEqual(snapshot["counts"]["failed"], 1)
        self.assertEqual(snapshot["counts"]["byKind"]["discussion"], 2)
        self.assertEqual(snapshot["counts"]["byKind"]["delegation"], 1)
        self.assertEqual(len(snapshot["sessions"]), 2)

    def test_detail_includes_child_runs_handoffs_and_shared_resources(self) -> None:
        root = self._create("Parent")
        child = agent_sessions.create_session(
            kind="discussion-agent",
            parent_session_id=root["id"],
        )
        grandchild = agent_sessions.create_session(
            kind="discussion-agent",
            parent_session_id=child["id"],
        )
        completed_child = agent_sessions.create_session(
            kind="discussion-agent",
            parent_session_id=root["id"],
        )
        agent_sessions.finish_session(completed_child["id"], "completed")
        handoff = agent_sessions.create_handoff(
            root["id"],
            "target-1",
            "Continue",
        )
        agent_sessions.update_handoff(
            handoff["id"],
            status="running",
            target_session_id=child["id"],
        )
        resource = agent_sessions.share_resource(
            root["id"],
            kind="file",
            uri="E:/workspace/context.md",
        )
        second_resource = agent_sessions.share_resource(
            grandchild["id"],
            kind="artifact",
            uri="E:/workspace/result.json",
        )

        detail = agent_session_service.get_session_detail(root["id"])

        self.assertEqual(
            [item["id"] for item in detail["children"]],
            [child["id"], completed_child["id"]],
        )
        self.assertEqual(
            [item["id"] for item in detail["relatedSessions"]],
            [child["id"], grandchild["id"], completed_child["id"]],
        )
        self.assertEqual([item["id"] for item in detail["handoffs"]], [handoff["id"]])
        self.assertEqual(
            [item["id"] for item in detail["resources"]],
            [resource["id"], second_resource["id"]],
        )
        self.assertEqual(detail["counts"]["children"], 2)
        self.assertEqual(detail["counts"]["relatedSessions"], 3)
        self.assertEqual(detail["counts"]["handoffs"], 1)
        self.assertEqual(detail["counts"]["resources"], 2)
        child_detail = agent_session_service.get_session_detail(child["id"])
        self.assertEqual(
            [item["id"] for item in child_detail["children"]],
            [grandchild["id"]],
        )
        self.assertEqual(
            {item["id"] for item in child_detail["relatedSessions"]},
            {root["id"], grandchild["id"], completed_child["id"]},
        )
        self.assertEqual(child_detail["counts"]["relatedSessions"], 3)
        root_cards = agent_session_service.list_session_cards()
        self.assertEqual([item["id"] for item in root_cards], [root["id"]])
        self.assertEqual(root_cards[0]["childCount"], 2)
        self.assertEqual(root_cards[0]["activeChildCount"], 1)
        self.assertEqual(root_cards[0]["handoffCount"], 1)
        self.assertEqual(root_cards[0]["activeHandoffCount"], 1)
        self.assertEqual(root_cards[0]["resourceCount"], 2)
        self.assertEqual(root_cards[0]["agentRunCount"], 3)
        self.assertEqual(root_cards[0]["activeAgentCount"], 2)
        self.assertEqual(
            {
                item["id"]
                for item in agent_session_service.list_session_cards(
                    include_children=True
                )
            },
            {root["id"], child["id"], grandchild["id"], completed_child["id"]},
        )
        self.assertEqual(
            agent_session_service.session_snapshot()["counts"]["total"],
            1,
        )

    def test_subscription_can_filter_one_session(self) -> None:
        first = self._create("First")
        second = self._create("Second")
        received = []
        unsubscribe = agent_session_service.subscribe_session_events(
            received.append, session_id=first["id"]
        )
        try:
            agent_sessions.append_message(
                first["id"], role="assistant", kind="speaker", content="Wanted"
            )
            agent_sessions.append_message(
                second["id"], role="assistant", kind="speaker", content="Ignored"
            )
            agent_sessions.finish_session(first["id"], "completed")
        finally:
            unsubscribe()

        self.assertEqual(
            [item["type"] for item in received],
            ["agent.message.created", "agent.session.finished"],
        )
        self.assertTrue(
            all(item["payload"]["sessionId"] == first["id"] for item in received)
        )

    def test_subscription_includes_normalized_runtime_events(self) -> None:
        session = self._create("Live runtime")
        received = []
        unsubscribe = agent_session_service.subscribe_session_events(
            received.append,
            session_id=session["id"],
        )
        try:
            get_event_bus().publish(
                "agent.runtime.delta",
                {
                    "sessionId": session["id"],
                    "turnId": "turn-1",
                    "text": "chunk",
                },
                source="test",
            )
            get_event_bus().publish(
                "agent.runtime.delta",
                {
                    "sessionId": "other",
                    "turnId": "turn-2",
                    "text": "ignored",
                },
                source="test",
            )
        finally:
            unsubscribe()

        self.assertEqual([event["type"] for event in received], ["agent.runtime.delta"])
        self.assertEqual(received[0]["payload"]["text"], "chunk")

    def test_parent_subscription_includes_child_runtime_events(self) -> None:
        parent = self._create("Parent")
        child = agent_sessions.create_session(
            kind="discussion-agent",
            parent_session_id=parent["id"],
        )
        received = []
        unsubscribe = agent_session_service.subscribe_session_events(
            received.append,
            session_id=parent["id"],
        )
        try:
            get_event_bus().publish(
                "agent.runtime.delta",
                {
                    "sessionId": child["id"],
                    "turnId": "child-turn",
                    "text": "child chunk",
                },
                source="test",
            )
        finally:
            unsubscribe()

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["payload"]["sessionId"], child["id"])

    def test_cancel_uses_registered_runtime_controller(self) -> None:
        session = self._create("Cancelable")
        cancelled = []
        received = []
        unsubscribe_events = agent_session_service.subscribe_session_events(
            received.append,
            session_id=session["id"],
        )
        unregister = agent_session_service.register_session_controller(
            session["id"],
            lambda: cancelled.append(session["id"]),
        )
        try:
            card = agent_session_service.list_session_cards(status="running")[0]
            self.assertTrue(card["cancellable"])

            result = agent_session_service.cancel_session(session["id"])

            self.assertTrue(result["ok"])
            self.assertEqual(result["reason"], "cancel_requested")
            self.assertEqual(cancelled, [session["id"]])
            self.assertFalse(
                agent_session_service.list_session_cards(status="running")[0][
                    "cancellable"
                ]
            )
            self.assertEqual(
                [event["type"] for event in received],
                [
                    "agent.session.control_ready",
                    "agent.session.cancel_requested",
                ],
            )
        finally:
            unregister()
            unsubscribe_events()

    def test_cancel_reports_unavailable_and_finished_sessions(self) -> None:
        session = self._create("Unavailable")
        unavailable = agent_session_service.cancel_session(session["id"])
        self.assertFalse(unavailable["ok"])
        self.assertEqual(unavailable["reason"], "controller_unavailable")

        agent_sessions.finish_session(session["id"], "completed")
        finished = agent_session_service.cancel_session(session["id"])
        self.assertFalse(finished["ok"])
        self.assertEqual(finished["reason"], "not_running")

    def test_send_session_input_accepts_only_single_agent_sessions(self) -> None:
        calls = []

        class FakeHost:
            def get_session(self, session_id):
                if session_id == "missing":
                    return None
                if session_id == "discussion":
                    return {"id": session_id, "agent_target_id": ""}
                return {"id": session_id, "agent_target_id": "target-1"}

            def send_input(self, session_id, content, **kwargs):
                calls.append((session_id, content, kwargs))
                return {"sessionId": session_id, "turnId": "turn-1"}

        with patch.object(agent_session_service, "get_agent_host", return_value=FakeHost()):
            accepted = agent_session_service.send_session_input(
                "agent-session",
                "继续检查边界",
                client_submit_id="desktop-submit-1",
            )
            missing = agent_session_service.send_session_input(
                "missing",
                "继续",
                client_submit_id="desktop-submit-2",
            )
            unsupported = agent_session_service.send_session_input(
                "discussion",
                "中途改变要求",
                client_submit_id="desktop-submit-3",
            )
            empty = agent_session_service.send_session_input(
                "agent-session",
                "   ",
                client_submit_id="desktop-submit-4",
            )

        self.assertTrue(accepted["ok"])
        self.assertEqual(accepted["execution"]["turnId"], "turn-1")
        self.assertEqual(calls[0][2]["client_submit_id"], "desktop-submit-1")
        self.assertEqual(missing["reason"], "session_not_found")
        self.assertEqual(unsupported["reason"], "unsupported_session_type")
        self.assertEqual(empty["reason"], "input_empty")
        self.assertEqual(len(calls), 1)

    def test_send_session_input_maps_busy_runtime_without_leaking_error(self) -> None:
        class FakeHost:
            def get_session(self, session_id):
                return {"id": session_id, "agent_target_id": "target-1"}

            def send_input(self, *_args, **_kwargs):
                raise RuntimeBusyError("provider secret must not escape")

        with patch.object(agent_session_service, "get_agent_host", return_value=FakeHost()):
            result = agent_session_service.send_session_input(
                "agent-session",
                "继续",
                client_submit_id="desktop-submit-busy",
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "session_busy")
        self.assertNotIn("secret", str(result))

    def test_failed_session_classifies_latest_error_message(self) -> None:
        session = self._create("Provider failure")
        agent_sessions.append_message(session["id"], role="system", kind="error", content="HTTP 400 provider model rejected", status="failed")
        agent_sessions.finish_session(session["id"], "failed")
        card = agent_session_service.list_session_cards(status="failed")[0]
        workspace = agent_session_service.project_workspace([card])
        self.assertIn("provider_error", workspace["facts"]["sessions"][0]["attentionReasons"])

    def test_unknown_session_returns_none(self) -> None:
        self.assertIsNone(agent_session_service.get_session_detail("missing"))
        self.assertIsNone(agent_session_service.get_session_updates("missing"))

    def test_error_classification_uses_specific_evidence(self) -> None:
        cases = [
            ("API 调用失败: connection refused https://api.example.com", "network_error"),
            ("HTTP 401 Unauthorized", "provider_error"),
            ("process exited with code 1", "agent_error"),
            ("模型请求失败", "provider_error"),
            ("请求超时", "network_error"),
            ("task 400 completed; agent model report missing", "execution_error"),
            ("", None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(agent_session_service._error_reason(text), expected)

    def test_latest_error_is_not_limited_to_first_page(self) -> None:
        session = self._create("Long conversation")
        agent_sessions.append_message(session["id"], role="system", kind="error", content="HTTP 400")
        # Simulate a long history without generating hundreds of event callbacks.
        with agent_sessions._connect() as conn:
            conn.execute("UPDATE agent_messages SET version = 501 WHERE session_id = ?", (session["id"],))
        agent_sessions.append_message(session["id"], role="system", kind="error", content="network timeout")
        agent_sessions.finish_session(session["id"], "failed")
        card = agent_session_service.list_session_cards()[0]
        self.assertEqual(card["error"], "network timeout")
        self.assertEqual(card["errorReason"], "network_error")
        agent_sessions.finish_session(session["id"], "completed")
        card = agent_session_service.list_session_cards()[0]
        self.assertEqual(card["error"], "")
        self.assertIsNone(card["errorReason"])

    def test_failure_without_error_stays_generic(self) -> None:
        session = self._create("No recorded error")
        agent_sessions.finish_session(session["id"], "failed")
        card = agent_session_service.list_session_cards()[0]
        self.assertEqual(agent_session_service._workspace_attention_reasons(card), ["failed"])

    def test_deletion_rejects_live_runtime_and_preserves_messages(self) -> None:
        session = self._create("Still running")
        agent_sessions.append_message(session["id"], role="system", kind="error", content="keep")
        with patch.object(agent_session_service, "get_agent_host") as host:
            host.return_value.has_runtime.return_value = True
            with self.assertRaises(RuntimeBusyError):
                agent_session_service.delete_session(session["id"])
        self.assertEqual(len(agent_sessions.list_messages(session["id"])), 1)

    def test_deletion_clears_orphan_record_and_messages(self) -> None:
        session = self._create("Old disconnected session")
        agent_sessions.append_message(session["id"], role="system", kind="error", content="old")
        with patch.object(agent_session_service, "get_agent_host") as host:
            host.return_value.has_runtime.return_value = False
            self.assertTrue(agent_session_service.delete_session(session["id"]))
        self.assertIsNone(agent_sessions.get_session(session["id"]))
        self.assertEqual(agent_sessions.list_messages(session["id"]), [])
        self.assertFalse(agent_session_service.delete_session(session["id"]))

    def test_deleting_root_removes_related_child_sessions(self) -> None:
        root = self._create("Root discussion")
        child = agent_sessions.create_session(
            kind="agent",
            title="Child run",
            topic="Child run",
            parent_session_id=root["id"],
            root_session_id=root["id"],
            participants=[{"id": "coder", "name": "Coder", "providerId": "local"}],
        )
        with patch.object(agent_session_service, "get_agent_host") as host:
            host.return_value.has_runtime.return_value = False
            self.assertTrue(agent_session_service.delete_session(root["id"]))
        self.assertIsNone(agent_sessions.get_session(root["id"]))
        self.assertIsNone(agent_sessions.get_session(child["id"]))


if __name__ == "__main__":
    unittest.main()
