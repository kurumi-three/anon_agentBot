from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from personai.agent import sessions as agent_sessions
from personai.agent.collaboration_sessions import create_persisted_events
from personai.event_bus import get_event_bus


def _events(**overrides):
    values = {
        "on_moderator": None,
        "on_speaker_start": None,
        "on_delta": None,
        "on_speaker_done": None,
        "on_summary": None,
        "on_error": None,
        "on_timing": None,
        "on_finished": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class DiscussionSessionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        get_event_bus().clear_history()
        self.participants = [
            {"id": "coder", "name": "Coder", "providerId": "local"}
        ]

    def tearDown(self) -> None:
        get_event_bus().clear_history()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_callbacks_persist_complete_messages_but_not_deltas(self) -> None:
        received = []
        downstream = _events(
            on_delta=lambda member_id, text: received.append(
                ("delta", member_id, text)
            ),
            on_summary=lambda text: received.append(("summary", text)),
            on_finished=lambda: received.append(("finished",)),
        )
        wrapped, session_id = create_persisted_events(
            topic="Implement cross-model discussion",
            participants=self.participants,
            events=downstream,
            kind="discussion",
        )

        wrapped.on_moderator("Analyze the protocol")
        wrapped.on_speaker_start("coder", "Coder")
        wrapped.on_delta("coder", "stream-one")
        wrapped.on_delta("coder", "stream-two")
        wrapped.on_speaker_done("coder", "Complete response")
        wrapped.on_summary("Final result")
        wrapped.on_finished()

        messages = agent_sessions.list_messages(session_id)
        self.assertEqual(
            [item["kind"] for item in messages],
            ["moderator", "speaker", "summary"],
        )
        self.assertEqual(
            [item["content"] for item in messages],
            ["Analyze the protocol", "Complete response", "Final result"],
        )
        self.assertEqual(
            agent_sessions.get_session(session_id)["status"], "completed"
        )
        self.assertEqual(
            received[-2:], [("summary", "Final result"), ("finished",)]
        )

        turn_id = messages[1]["turn_id"]
        self.assertIsNotNone(turn_id)
        self.assertEqual(agent_sessions.get_turn(turn_id)["status"], "completed")

    def test_error_closes_session_and_active_turn_as_failed(self) -> None:
        errors = []
        wrapped, session_id = create_persisted_events(
            topic="Failure test",
            participants=self.participants,
            events=_events(on_error=errors.append),
            kind="delegation",
        )

        wrapped.on_speaker_start("coder", "Coder")
        wrapped.on_error("Model unavailable")
        wrapped.on_finished()

        messages = agent_sessions.list_messages(session_id)
        self.assertEqual(messages[0]["kind"], "error")
        self.assertEqual(messages[0]["status"], "failed")
        self.assertEqual(agent_sessions.get_session(session_id)["status"], "failed")
        turn_events = [
            item
            for item in get_event_bus().recent(limit=20)
            if item["type"] == "agent.turn.finished"
        ]
        self.assertEqual(turn_events[-1]["payload"]["status"], "failed")
        self.assertEqual(errors, ["Model unavailable"])

    def test_finished_without_summary_marks_cancelled(self) -> None:
        wrapped, session_id = create_persisted_events(
            topic="Cancellation test",
            participants=self.participants,
            events=_events(),
            kind="discussion",
        )
        wrapped.on_finished()
        self.assertEqual(
            agent_sessions.get_session(session_id)["status"], "cancelled"
        )


if __name__ == "__main__":
    unittest.main()
