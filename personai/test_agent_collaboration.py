from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from personai import delegation, discussion
from personai.agent_collaboration import (
    AgentTurnOutcome,
    ChildRunRegistry,
    run_member_agent,
)


class _FakeHost:
    def __init__(self, *, finish: bool = True) -> None:
        self.finish = finish
        self.start_kwargs = None
        self.events = None
        self.cancelled = []

    def resolve_target_for_member(self, member_id):
        return {"id": "target-1", "memberId": member_id}

    def list_shared_resources(self, _session_id):
        return [
            {
                "kind": "file",
                "uri": "E:/workspace/shared.md",
                "label": "Shared",
            }
        ]

    def start_agent(self, _target_id, **kwargs):
        self.start_kwargs = kwargs
        self.events = kwargs["events"]
        if self.finish:
            def complete():
                self.events.on_delta("A")
                self.events.on_message("Agent result")
                self.events.on_finished("completed")

            threading.Thread(target=complete, daemon=True).start()
        return {"sessionId": "child-session", "turnId": "child-turn"}

    def cancel_session(self, session_id):
        self.cancelled.append(session_id)
        if self.events and self.events.on_finished:
            self.events.on_finished("cancelled")
        return {"ok": True}

    def wait_for_turn(self, _turn_id, *, timeout=None):
        return {
            "status": "completed" if self.finish else "cancelled",
            "response": "Agent result" if self.finish else "",
            "error": "",
        }


class AgentCollaborationTest(unittest.TestCase):
    def test_run_member_agent_starts_child_and_waits_for_normalized_result(self) -> None:
        host = _FakeHost()
        deltas = []
        registry = ChildRunRegistry()

        outcome = run_member_agent(
            {"id": "member-1", "name": "Builder"},
            system_prompt="System",
            user_content="Work",
            parent_session_id="parent-session",
            parent_turn_id="parent-turn",
            workspace_id="workspace-1",
            on_delta=deltas.append,
            registry=registry,
            host=host,
        )

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.text, "Agent result")
        self.assertEqual(deltas, ["A"])
        self.assertEqual(host.start_kwargs["parent_session_id"], "parent-session")
        self.assertEqual(host.start_kwargs["parent_turn_id"], "parent-turn")
        self.assertIn("E:/workspace/shared.md", host.start_kwargs["content"])
        self.assertEqual(registry.snapshot(), [])

    def test_parent_cancellation_cancels_exact_child_session(self) -> None:
        host = _FakeHost(finish=False)
        registry = ChildRunRegistry()

        outcome = run_member_agent(
            {"id": "member-1", "name": "Builder"},
            system_prompt="System",
            user_content="Work",
            registry=registry,
            should_stop=lambda: host.start_kwargs is not None,
            host=host,
        )

        self.assertEqual(outcome.status, "cancelled")
        self.assertEqual(host.cancelled, ["child-session"])
        self.assertEqual(registry.snapshot(), [])

    def test_discussion_speaker_uses_child_agent_runtime(self) -> None:
        received = []
        events = discussion.DiscussionEvents(
            on_speaker_start=lambda member_id, _name: received.append(
                ("start", member_id)
            ),
            on_speaker_done=lambda member_id, text: received.append(
                ("done", member_id, text)
            ),
        )
        events.active_turn_id = lambda _member_id: "parent-turn"
        member = {"id": "member-1", "name": "Builder", "persona": "Builds"}
        disc = discussion.Discussion(
            topic="Build feature",
            participants=[member],
            events=events,
            session_id="parent-session",
            workspace_id="workspace-1",
        )

        with patch(
            "personai.discussion.run_member_agent",
            return_value=AgentTurnOutcome(
                session_id="child-session",
                turn_id="child-turn",
                target_id="target-1",
                status="completed",
                text="Discussion result",
            ),
        ) as run:
            discussion._speak(disc, member)

        self.assertEqual(disc._transcript[0].text, "Discussion result")
        self.assertEqual(
            received,
            [
                ("start", "member-1"),
                ("done", "member-1", "Discussion result"),
            ],
        )
        self.assertEqual(run.call_args.kwargs["parent_session_id"], "parent-session")
        self.assertEqual(run.call_args.kwargs["parent_turn_id"], "parent-turn")
        self.assertEqual(run.call_args.kwargs["kind"], "discussion-agent")

    def test_delegation_worker_uses_child_agent_runtime(self) -> None:
        received = []
        events = discussion.DiscussionEvents(
            on_speaker_start=lambda member_id, _name: received.append(
                ("start", member_id)
            ),
            on_speaker_done=lambda member_id, text: received.append(
                ("done", member_id, text)
            ),
        )
        events.active_turn_id = lambda _member_id: "parent-turn"
        member = {"id": "member-1", "name": "Builder", "persona": "Builds"}
        deleg = delegation.Delegation(
            task="Build feature",
            workers=[member],
            events=events,
            session_id="parent-session",
            workspace_id="workspace-1",
        )
        step = delegation._Step("member-1", "Builder", "Implement")

        with patch(
            "personai.delegation.run_member_agent",
            return_value=AgentTurnOutcome(
                session_id="child-session",
                turn_id="child-turn",
                target_id="target-1",
                status="completed",
                text="Delegation result",
            ),
        ) as run:
            delegation._execute(deleg, member, step, [])

        self.assertEqual(step.result, "Delegation result")
        self.assertEqual(
            received,
            [
                ("start", "member-1"),
                ("done", "member-1", "Delegation result"),
            ],
        )
        self.assertEqual(run.call_args.kwargs["parent_session_id"], "parent-session")
        self.assertEqual(run.call_args.kwargs["parent_turn_id"], "parent-turn")
        self.assertEqual(run.call_args.kwargs["kind"], "delegation-agent")


if __name__ == "__main__":
    unittest.main()
