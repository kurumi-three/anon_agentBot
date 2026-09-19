"""Headless task-event tests for the web canvas bridge."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal

from personai import agent_discussion_control_service, agent_session_service
from personai.event_bus import get_event_bus
from personai.task_canvas_window import _TASK_EVENT_TYPES, _TaskCanvasBridge


class _FakeWindow(QObject):
    finished = Signal(int)


class _FakeManager:
    pass


class TaskCanvasBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.bus = get_event_bus()
        self.bus.clear_history()

    def tearDown(self) -> None:
        self.bus.clear_history()

    def test_task_events_refresh_snapshot_only_and_cleanup_is_idempotent(self) -> None:
        baseline = self.bus.subscriber_count
        window = _FakeWindow()
        snapshots: list[str] = []
        agent_events: list[str] = []

        with patch.object(
            _TaskCanvasBridge,
            "snapshot",
            return_value='{"snapshot":true}',
        ):
            bridge = _TaskCanvasBridge(_FakeManager(), window)
            bridge.snapshotChanged.connect(snapshots.append)
            bridge.agentEvent.connect(agent_events.append)
            self.addCleanup(bridge._cleanup)

            # sessions + tasks + knowledge 三路总线订阅
            self.assertEqual(self.bus.subscriber_count, baseline + 3)
            for event_type in sorted(_TASK_EVENT_TYPES):
                self.bus.publish(event_type, {"taskId": "task-test"}, source="test")

            self.assertEqual(len(snapshots), len(_TASK_EVENT_TYPES))
            self.assertEqual(agent_events, [])

            # 知识库变化也走快照通道刷新
            self.bus.publish("knowledge.updated", {"count": 1}, source="test")
            self.assertEqual(len(snapshots), len(_TASK_EVENT_TYPES) + 1)

            self.bus.publish("unrelated.event", {}, source="test")
            self.assertEqual(len(snapshots), len(_TASK_EVENT_TYPES) + 1)

            window.finished.emit(0)
            bridge._cleanup()
            self.assertEqual(self.bus.subscriber_count, baseline)

            self.bus.publish("task.updated", {"taskId": "task-test"}, source="test")
            self.assertEqual(len(snapshots), len(_TASK_EVENT_TYPES) + 1)
            self.assertEqual(agent_events, [])

    def test_continue_session_forwards_input_and_returns_snapshot(self) -> None:
        window = _FakeWindow()
        result = {
            "ok": True,
            "reason": "accepted",
            "sessionId": "session-1",
            "execution": {"turnId": "turn-2"},
        }
        snapshot = {"schemaVersion": 2, "agentSessions": {"sessions": []}}

        with (
            patch.object(
                agent_session_service,
                "send_session_input",
                return_value=result,
            ) as send_session_input,
            patch.object(_TaskCanvasBridge, "_snapshot", return_value=snapshot),
        ):
            bridge = _TaskCanvasBridge(_FakeManager(), window)
            self.addCleanup(bridge._cleanup)

            response = json.loads(
                bridge.continueSession(
                    "session-1",
                    "继续要求",
                    "submit-1",
                )
            )

        send_session_input.assert_called_once_with(
            "session-1",
            "继续要求",
            client_submit_id="submit-1",
        )
        self.assertEqual(response, {
            "result": {**result, "commandType": "input", "clientSubmitId": "submit-1"},
            "snapshot": snapshot,
        })

    def test_tool_evidence_paging_and_event_do_not_refresh_whole_workspace(self) -> None:
        bridge = _TaskCanvasBridge(_FakeManager(), _FakeWindow())
        self.addCleanup(bridge._cleanup)
        events = []
        bridge.agentEvent.connect(events.append)
        page = {'sessionId': 'one', 'items': [], 'total': 0, 'hasMore': False, 'nextBefore': 0}
        with patch.object(bridge._harness, 'tool_executions', return_value=page) as query:
            self.assertEqual(json.loads(bridge.toolExecutions('one', 20, 10)), page)
        query.assert_called_once_with('one', before=20, limit=10)
        with patch.object(bridge._harness, 'tool_executions', side_effect=OSError('unavailable')):
            self.assertIsNone(json.loads(bridge.toolExecutions('one', 20, 10)))
        with patch.object(bridge, '_publish_snapshot') as refresh:
            bridge._publish_session_event(json.dumps({'type': 'agent.tool.updated', 'payload': {}}))
            bridge._publish_session_event(json.dumps({'type': 'agent.runtime.interaction',
                'payload': {'interaction': {'type': 'tool_call', 'status': 'running'}}}))
        self.assertEqual(len(events), 2)
        refresh.assert_not_called()
        with patch.object(bridge, '_publish_snapshot') as refresh:
            bridge._publish_session_event(json.dumps({'type': 'agent.runtime.interaction',
                'payload': {'interaction': {'type': 'confirmation', 'status': 'waiting'}}}))
        refresh.assert_called_once()

    def test_discussion_control_slots_forward_arguments_and_snapshot(self) -> None:
        window = _FakeWindow()
        snapshot = {"schemaVersion": 2, "agentSessions": {"sessions": []}}
        results = {
            "append": {"ok": True, "reason": "instruction_queued"},
            "pause": {"ok": True, "reason": "pause_requested"},
            "resume": {"ok": True, "reason": "resume_requested"},
            "retry": {"ok": True, "reason": "retry_queued"},
            "reconverge": {"ok": True, "reason": "reconverge_queued"},
        }

        with (
            patch.object(
                agent_discussion_control_service,
                "append_instruction",
                return_value=results["append"],
            ) as append_instruction,
            patch.object(
                agent_discussion_control_service,
                "pause_session",
                return_value=results["pause"],
            ) as pause_session,
            patch.object(
                agent_discussion_control_service,
                "resume_session",
                return_value=results["resume"],
            ) as resume_session,
            patch.object(
                agent_discussion_control_service,
                "retry_agent",
                return_value=results["retry"],
            ) as retry_agent,
            patch.object(
                agent_discussion_control_service,
                "reconverge_session",
                return_value=results["reconverge"],
            ) as reconverge_session,
            patch.object(_TaskCanvasBridge, "_snapshot", return_value=snapshot),
        ):
            bridge = _TaskCanvasBridge(_FakeManager(), window)
            self.addCleanup(bridge._cleanup)

            responses = {
                "append": json.loads(
                    bridge.appendDiscussionInstruction(
                        "session-1",
                        "补充安全边界",
                        "agent-1",
                        "append-1",
                    )
                ),
                "pause": json.loads(bridge.pauseDiscussion("session-1", "pause-1")),
                "resume": json.loads(bridge.resumeDiscussion("session-1", "resume-1")),
                "retry": json.loads(
                    bridge.retryDiscussionAgent(
                        "session-1",
                        "agent-1",
                        "retry-1",
                    )
                ),
                "reconverge": json.loads(
                    bridge.reconvergeDiscussion("session-1", "reconverge-1")
                ),
            }

        append_instruction.assert_called_once_with(
            "session-1",
            "补充安全边界",
            target="agent-1",
            client_submit_id="append-1",
        )
        pause_session.assert_called_once_with(
            "session-1",
            client_submit_id="pause-1",
        )
        resume_session.assert_called_once_with(
            "session-1",
            client_submit_id="resume-1",
        )
        retry_agent.assert_called_once_with(
            "session-1",
            "agent-1",
            client_submit_id="retry-1",
        )
        reconverge_session.assert_called_once_with(
            "session-1",
            client_submit_id="reconverge-1",
        )
        for name, response in responses.items():
            command_types = {
                "append": "append_instruction", "pause": "pause",
                "resume": "resume", "retry": "retry_agent", "reconverge": "reconverge",
            }
            self.assertEqual(
                response,
                {"result": {
                    **results[name], "sessionId": "session-1",
                    "commandType": command_types[name],
                    "clientSubmitId": f"{name}-1",
                }, "snapshot": snapshot},
            )


if __name__ == "__main__":
    unittest.main()


class RemoveTaskBridgeTest(unittest.TestCase):
    """removeTask 槽:运行中的先停再删,返回最新快照。"""

    def test_stops_then_removes_and_returns_snapshot(self) -> None:
        from personai import task_service

        window = _FakeWindow()
        snapshot = {"schemaVersion": 2, "tasks": []}
        calls: list[tuple[str, str]] = []

        class _Mgr:
            def stop_canvas_task(self, task_id: str) -> None:
                calls.append(("stop", task_id))

        def _fake_remove(task_id: str, *, source: str = "") -> bool:
            calls.append(("remove", task_id))
            return True

        with (
            patch.object(task_service, "remove_task", side_effect=_fake_remove),
            patch.object(_TaskCanvasBridge, "_snapshot", return_value=snapshot),
        ):
            bridge = _TaskCanvasBridge(_Mgr(), window)
            self.addCleanup(bridge._cleanup)
            response = json.loads(bridge.removeTask("task-1"))

        self.assertEqual(calls, [("stop", "task-1"), ("remove", "task-1")])
        self.assertEqual(response, snapshot)

    def test_remove_survives_stop_failure(self) -> None:
        from personai import task_service

        window = _FakeWindow()
        removed: list[str] = []

        class _Mgr:
            def stop_canvas_task(self, task_id: str) -> None:
                raise RuntimeError("停不下来")

        with (
            patch.object(
                task_service,
                "remove_task",
                side_effect=lambda tid, *, source="": removed.append(tid) or True,
            ),
            patch.object(_TaskCanvasBridge, "_snapshot", return_value={}),
        ):
            bridge = _TaskCanvasBridge(_Mgr(), window)
            self.addCleanup(bridge._cleanup)
            bridge.removeTask("task-2")

        self.assertEqual(removed, ["task-2"])
