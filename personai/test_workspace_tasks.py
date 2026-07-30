"""Workspace task store behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from personai.workspace_tasks import (
    add_task,
    list_tasks,
    remove_task,
    update_task,
)


class WorkspaceTasksTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)
        self.store_path = self.data_dir / "workspace-tasks.json"

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def write_store(self, data) -> None:
        self.store_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_add_and_list_roundtrip_with_defaults(self) -> None:
        task = add_task("重构登录模块", "先讨论方案再拆步骤", pos=[300, 240])
        self.assertTrue(task["id"].startswith("task-"))
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["result"], "")
        self.assertEqual(task["memberIds"], [])
        self.assertEqual(task["pos"], [300, 240])
        self.assertIn("createdAt", task)

        listed = list_tasks()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["title"], "重构登录模块")

    def test_add_allows_empty_title_and_coerces_bad_pos(self) -> None:
        task = add_task(pos="not-a-pos")
        self.assertEqual(task["title"], "")
        self.assertEqual(task["pos"], [200, 200])

    def test_update_whitelist_and_updated_at_bump(self) -> None:
        task = add_task("t")
        updated = update_task(
            task["id"],
            title="新标题",
            desc="新描述",
            status="done",
            result="结论文本",
            memberIds=["helper-1", "helper-1", "", "helper-2"],
            pos=[10, 20],
            id="hack-id",          # 白名单外,应忽略
            nonsense="x",
        )
        self.assertEqual(updated["title"], "新标题")
        self.assertEqual(updated["status"], "done")
        self.assertEqual(updated["result"], "结论文本")
        self.assertEqual(updated["memberIds"], ["helper-1", "helper-2"])
        self.assertEqual(updated["pos"], [10, 20])
        self.assertEqual(updated["id"], task["id"])  # id 没被改掉
        self.assertNotIn("nonsense", updated)

        on_disk = list_tasks()[0]
        self.assertEqual(on_disk["status"], "done")

    def test_update_unknown_id_returns_none(self) -> None:
        add_task("t")
        self.assertIsNone(update_task("task-nope", title="x"))

    def test_running_never_persists(self) -> None:
        task = add_task("t")
        # update 拒写 running
        after = update_task(task["id"], status="running")
        self.assertEqual(after["status"], "pending")
        # 磁盘上有遗留 running(如进程崩溃)也归一化回 pending
        self.write_store(
            {"tasks": [{"id": "task-x", "title": "遗留", "status": "running"}]}
        )
        self.assertEqual(list_tasks()[0]["status"], "pending")

    def test_corrupt_or_wrong_shape_store_returns_empty(self) -> None:
        self.store_path.write_text("{corrupt", encoding="utf-8")
        self.assertEqual(list_tasks(), [])
        self.write_store({"tasks": "not-a-list"})
        self.assertEqual(list_tasks(), [])
        self.write_store({"tasks": [{"no": "id"}, "junk", {"id": "task-ok"}]})
        listed = list_tasks()
        self.assertEqual([t["id"] for t in listed], ["task-ok"])
        self.assertEqual(listed[0]["status"], "pending")
        self.assertEqual(listed[0]["memberIds"], [])

    def test_remove_is_idempotent_and_no_tmp_residue(self) -> None:
        task = add_task("t")
        remove_task(task["id"])
        remove_task(task["id"])  # 二次删除不抛
        self.assertEqual(list_tasks(), [])
        self.assertFalse(self.store_path.with_suffix(".json.tmp").exists())

    def test_concurrent_adds_do_not_lose_writes(self) -> None:
        count = 24
        barrier = threading.Barrier(count + 1)

        def create(index: int) -> dict:
            barrier.wait()
            return add_task(f"concurrent-{index}")

        with ThreadPoolExecutor(max_workers=count) as executor:
            futures = [executor.submit(create, index) for index in range(count)]
            barrier.wait()
            created = [future.result(timeout=5.0) for future in futures]

        listed = list_tasks()
        self.assertEqual(len(listed), count)
        self.assertEqual(
            {task["id"] for task in listed},
            {task["id"] for task in created},
        )


if __name__ == "__main__":
    unittest.main()
