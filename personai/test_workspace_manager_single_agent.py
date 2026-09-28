"""Headless task behavior used by the unified desktop-pet workspace."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from personai import workspace_tasks
from personai.desktop.workspace_manager import WorkspaceManager, _TaskRunBridge


class _FakeHost:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []

    def resolve_target_for_member(self, member_id: str) -> dict | None:
        if member_id != "helper-1":
            return None
        return {"id": "target-helper-1"}

    def start_agent(self, target_id: str, **kwargs) -> dict:
        self.requests.append((target_id, kwargs))
        events = kwargs["events"]
        if events.on_started:
            events.on_started()
        if events.on_delta:
            events.on_delta("partial ")
        if events.on_message:
            events.on_message("final answer")
        if events.on_finished:
            events.on_finished("completed")
        return {"sessionId": "session-single-1"}

    def cancel_session(self, _session_id: str) -> dict:
        return {"ok": True}


class TaskRunBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.member = {
            "id": "helper-1",
            "name": "Builder",
            "description": "Builds focused implementation plans.",
            "instructions": "Produce a usable result and report verification.",
            "callConditions": ["The implementation boundary is clear."],
            "persona": "Legacy description that must not be authoritative.",
        }
        self.host = _FakeHost()

    def _run(self):
        completed: list[str] = []
        errors: list[str] = []
        finished: list[_TaskRunBridge] = []
        with patch(
            "personai.desktop.workspace_manager.get_agent_host",
            return_value=self.host,
        ):
            bridge = _TaskRunBridge(
                self.member,
                completed.append,
                errors.append,
                finished.append,
            )
            bridge.start(
                {"id": "task-1", "title": "Review", "desc": "Check risks"},
            )
        return bridge, completed, errors, finished

    def test_headless_member_starts_single_agent_task_session(self) -> None:
        bridge, completed, errors, finished = self._run()

        self.assertEqual(bridge.participant_ids, {"helper-1"})
        self.assertEqual(completed, ["final answer"])
        self.assertEqual(errors, [])
        self.assertEqual(finished, [bridge])
        self.assertEqual(len(self.host.requests), 1)
        target_id, request = self.host.requests[0]
        self.assertEqual(target_id, "target-helper-1")
        self.assertEqual(request["kind"], "task")
        self.assertEqual(request["workspace_id"], "task-1")
        self.assertEqual(request["content"], "Review\n\nCheck risks")
        self.assertIn(
            f"职责：{self.member['description']}",
            request["system_prompt"],
        )
        self.assertIn(
            f"工作方式：{self.member['instructions']}",
            request["system_prompt"],
        )
        self.assertIn(
            self.member["callConditions"][0],
            request["system_prompt"],
        )
        self.assertNotIn(self.member["persona"], request["system_prompt"])
        self.assertFalse(hasattr(bridge, "_pet"))

    def test_missing_agent_target_reports_a_safe_error(self) -> None:
        completed: list[str] = []
        errors: list[str] = []
        finished: list[_TaskRunBridge] = []
        missing = {**self.member, "id": "missing"}
        with patch(
            "personai.desktop.workspace_manager.get_agent_host",
            return_value=self.host,
        ):
            bridge = _TaskRunBridge(
                missing,
                completed.append,
                errors.append,
                finished.append,
            )
            bridge.start({"id": "task-2", "title": "Review", "desc": ""})

        self.assertEqual(completed, [])
        self.assertEqual(
            errors,
            ["找不到这个能力帮手对应的 AgentTarget。"],
        )
        self.assertEqual(finished, [bridge])


class WorkspaceManagerPersistenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.member = {
            "id": "helper-1",
            "name": "Builder",
            "tint": "#8db8ff",
        }

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_capability_binding_survives_manager_restart(self) -> None:
        with patch(
            "personai.desktop.workspace_manager.members_store.get_member",
            side_effect=lambda member_id: (
                dict(self.member) if member_id == self.member["id"] else None
            ),
        ):
            first = WorkspaceManager()
            task = first.create_canvas_task("Review", "Check risks")
            self.assertTrue(
                first.attach_member_to_task(self.member["id"], task["id"])
            )
            self.assertFalse(
                first.attach_member_to_task(self.member["id"], task["id"])
            )

            stored = workspace_tasks.list_tasks()[0]
            self.assertEqual(stored["memberIds"], [self.member["id"]])

            second = WorkspaceManager()
            overview = second.task_overview()

        self.assertEqual(overview[0]["linkedCount"], 1)
        self.assertEqual(
            overview[0]["linkedMembers"],
            [
                {
                    "id": "helper-1",
                    "name": "Builder",
                    "tint": "#8db8ff",
                }
            ],
        )

    def test_start_reports_success_after_synchronous_completion(self) -> None:
        host = _FakeHost()
        with (
            patch(
                "personai.desktop.workspace_manager.members_store.get_member",
                side_effect=lambda member_id: (
                    dict(self.member)
                    if member_id == self.member["id"]
                    else None
                ),
            ),
            patch(
                "personai.desktop.workspace_manager.get_agent_host",
                return_value=host,
            ),
        ):
            manager = WorkspaceManager()
            task = manager.create_canvas_task("Review", "Check risks")
            self.assertTrue(
                manager.attach_member_to_task(self.member["id"], task["id"])
            )

            self.assertTrue(manager.start_canvas_task(task["id"]))

            overview = manager.task_overview()

        self.assertEqual(overview[0]["status"], "done")
        self.assertFalse(overview[0]["running"])
        self.assertEqual(host.requests[0][0], "agent-target-personai-pet")


if __name__ == "__main__":
    unittest.main()
