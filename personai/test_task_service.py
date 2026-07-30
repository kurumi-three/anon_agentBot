from __future__ import annotations

import os
import tempfile
import unittest

from personai import task_service
from personai.event_bus import get_event_bus
from personai.growth import growth_counts, list_reflections
from personai.workspace_tasks import list_tasks


class TaskServiceTest(unittest.TestCase):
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

    def test_create_and_mark_running_publish_events(self) -> None:
        task = task_service.create_task("Review API", "Check compatibility", source="test")
        running = task_service.mark_running(
            task["id"], member_ids=["coder", "coder"], source="test"
        )

        self.assertEqual(running["status"], "running")
        self.assertEqual(list_tasks()[0]["status"], "pending")
        events = get_event_bus().recent(limit=10)
        self.assertEqual([item["type"] for item in events], ["task.created", "task.started"])
        self.assertEqual(events[1]["payload"]["memberIds"], ["coder"])

    def test_complete_task_persists_growth_and_event(self) -> None:
        task = task_service.create_task("Review API", "Check compatibility")
        completed = task_service.complete_task(
            task["id"], "No breaking changes", member_ids=["reviewer"]
        )

        self.assertEqual(completed["status"], "done")
        self.assertEqual(growth_counts()["tasksCompleted"], 1)
        reflection = list_reflections()[0]
        self.assertEqual(reflection["taskId"], task["id"])
        self.assertEqual(reflection["memberIds"], ["reviewer"])
        self.assertEqual(get_event_bus().recent(limit=1)[0]["type"], "task.completed")

    def test_fail_update_remove_and_snapshot(self) -> None:
        first = task_service.create_task("A")
        second = task_service.create_task("B")
        failed = task_service.fail_task(first["id"], "timeout")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(growth_counts()["tasksFailed"], 1)

        updated = task_service.update_task(second["id"], title="B2")
        self.assertEqual(updated["title"], "B2")
        snapshot = task_service.task_snapshot()
        self.assertEqual(snapshot["counts"]["total"], 2)
        self.assertEqual(snapshot["counts"]["error"], 1)

        self.assertTrue(task_service.remove_task(second["id"]))
        self.assertFalse(task_service.remove_task("missing"))
        self.assertEqual(get_event_bus().recent(limit=1)[0]["type"], "task.removed")

    def test_unknown_task_operations_return_none(self) -> None:
        self.assertIsNone(task_service.mark_running("missing"))
        self.assertIsNone(task_service.complete_task("missing", "x"))
        self.assertIsNone(task_service.fail_task("missing", "x"))
        self.assertIsNone(task_service.stop_task("missing"))


if __name__ == "__main__":
    unittest.main()
