"""书桌笺单测：解析、点名路由、扫描、归档、状态映射、结果回填。

纯逻辑全走临时目录，不碰真实 .personai/；巡检编排（process_note）用
假 workspace + monkeypatch 的 members/task_service 验证整条链。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai import desk_notes


class ParseNoteTest(unittest.TestCase):
    def test_heading_title_and_body(self) -> None:
        parsed = desk_notes.parse_note("# 查资料\n帮我查 trafilatura 的用法。", "a.md")
        self.assertEqual(parsed["title"], "查资料")
        self.assertIn("trafilatura", parsed["desc"])
        self.assertEqual(parsed["member_names"], [])

    def test_first_line_as_title(self) -> None:
        parsed = desk_notes.parse_note("整理周报\n下周一要。", "b.md")
        self.assertEqual(parsed["title"], "整理周报")

    def test_filename_fallback(self) -> None:
        parsed = desk_notes.parse_note("", "修复登录bug.md")
        self.assertEqual(parsed["title"], "修复登录bug")

    def test_at_mentions_single(self) -> None:
        parsed = desk_notes.parse_note("@调研帮手\n# 查一下\n正文", "c.md")
        self.assertEqual(parsed["member_names"], ["调研帮手"])
        self.assertEqual(parsed["title"], "查一下")
        self.assertNotIn("@", parsed["desc"])

    def test_at_mentions_multiple_forms(self) -> None:
        parsed = desk_notes.parse_note("@甲 @乙\n@丙、丁\n任务正文", "d.md")
        self.assertEqual(parsed["member_names"], ["甲", "乙", "丙", "丁"])

    def test_at_in_body_not_mention(self) -> None:
        parsed = desk_notes.parse_note("标题行\n联系 @某人 要资料", "e.md")
        self.assertEqual(parsed["member_names"], [])
        self.assertIn("@某人", parsed["desc"])

    def test_long_title_clipped(self) -> None:
        parsed = desk_notes.parse_note("啊" * 100, "f.md")
        self.assertLessEqual(len(parsed["title"]), 61)


class ResolveMembersTest(unittest.TestCase):
    _MEMBERS = [
        {"id": "m1", "name": "通用帮手"},
        {"id": "m2", "name": "调研帮手"},
        {"id": "m3", "name": "执行帮手"},
    ]

    def test_exact_match(self) -> None:
        self.assertEqual(
            desk_notes.resolve_members(["调研帮手"], self._MEMBERS), ["m2"]
        )

    def test_substring_match(self) -> None:
        self.assertEqual(desk_notes.resolve_members(["调研"], self._MEMBERS), ["m2"])

    def test_no_mention_falls_back_to_first(self) -> None:
        self.assertEqual(desk_notes.resolve_members([], self._MEMBERS), ["m1"])

    def test_unknown_name_falls_back(self) -> None:
        self.assertEqual(
            desk_notes.resolve_members(["不存在"], self._MEMBERS), ["m1"]
        )

    def test_multiple_dedup(self) -> None:
        self.assertEqual(
            desk_notes.resolve_members(["调研帮手", "执行", "调研"], self._MEMBERS),
            ["m2", "m3"],
        )

    def test_empty_members(self) -> None:
        self.assertEqual(desk_notes.resolve_members(["谁"], []), [])


class DeskFsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="desk_test_")
        self.desk = Path(self._tmp.name)
        (self.desk / desk_notes.DONE_DIR_NAME).mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, text: str = "内容") -> Path:
        p = self.desk / name
        p.write_text(text, "utf-8")
        return p

    def test_scan_filters_suffix_hidden_processed(self) -> None:
        a = self._write("a.md")
        self._write("b.txt")
        self._write("c.png")  # 非便签后缀
        self._write(".hidden.md")  # 隐藏文件
        found = desk_notes.scan_new_notes(self.desk, processed={"b.txt"})
        self.assertEqual([p.name for p in found], [a.name])

    def test_scan_missing_dir(self) -> None:
        self.assertEqual(
            desk_notes.scan_new_notes(self.desk / "nope", set()), []
        )

    def test_archive_moves_and_dedups(self) -> None:
        a = self._write("a.md", "第一张")
        t1 = desk_notes.archive_note(self.desk, a)
        self.assertEqual(t1.name, "a.md")
        self.assertFalse(a.exists())
        b = self._write("a.md", "重名第二张")
        t2 = desk_notes.archive_note(self.desk, b)
        self.assertEqual(t2.name, "a-1.md")

    def test_append_result(self) -> None:
        a = self._write("a.md", "原文")
        archived = desk_notes.archive_note(self.desk, a)
        ok = desk_notes.append_result(archived, "查到了三条", ok=True)
        self.assertTrue(ok)
        text = archived.read_text("utf-8")
        self.assertIn("原文", text)
        self.assertIn("## 结果", text)
        self.assertIn("查到了三条", text)

    def test_append_result_failure_header(self) -> None:
        a = self._write("a.md")
        archived = desk_notes.archive_note(self.desk, a)
        desk_notes.append_result(archived, "模型超时", ok=False)
        self.assertIn("## 失败", archived.read_text("utf-8"))

    def test_append_result_missing_file(self) -> None:
        self.assertFalse(
            desk_notes.append_result(self.desk / "nope.md", "x", ok=True)
        )


class StateTest(unittest.TestCase):
    def test_round_trip_and_pop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="desk_state_") as tmp:
            path = Path(tmp) / "state.json"
            state = desk_notes.load_state(path)
            desk_notes.record_note_task(state, task_id="t1", archived_name="a.md")
            desk_notes.save_state(state, path)

            loaded = desk_notes.load_state(path)
            self.assertEqual(
                desk_notes.pop_note_for_task(loaded, "t1"), "a.md"
            )
            self.assertIsNone(desk_notes.pop_note_for_task(loaded, "t1"))
            self.assertIsNone(desk_notes.pop_note_for_task(loaded, "无"))

    def test_corrupt_state_resets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="desk_state_") as tmp:
            path = Path(tmp) / "state.json"
            path.write_text("not json", "utf-8")
            self.assertEqual(desk_notes.load_state(path), {"notes": {}})


class _FakeWorkspace:
    def __init__(self) -> None:
        self.attached: list[tuple[str, str]] = []
        self.started: list[str] = []

    def attach_member_to_task(self, member_id: str, task_id: str) -> bool:
        self.attached.append((member_id, task_id))
        return True

    def start_canvas_task(self, task_id: str) -> bool:
        self.started.append(task_id)
        return True


class ProcessNoteTest(unittest.TestCase):
    """整条链：便签 → 任务 + 绑定 + 启动 + 归档 + 状态登记。"""

    def test_note_becomes_running_task(self) -> None:
        from personai.services import desk_watcher_service as svc

        with tempfile.TemporaryDirectory(prefix="desk_e2e_") as tmp:
            root = Path(tmp)
            desk = root / "desk"
            (desk / desk_notes.DONE_DIR_NAME).mkdir(parents=True)
            note = desk / "查资料.md"
            note.write_text("@调研帮手\n# 查 trafilatura\n正文", "utf-8")

            created: dict = {}

            def fake_create(title, desc, source=""):
                created.update(title=title, desc=desc, source=source)
                return {"id": "task-1", "title": title}

            workspace = _FakeWorkspace()
            state_path = root / "state.json"
            with patch.object(desk_notes, "get_desk_dir", return_value=desk), patch.object(
                desk_notes, "_state_path", return_value=state_path
            ), patch.object(
                svc.members_store,
                "list_members",
                return_value=[{"id": "m2", "name": "调研帮手"}],
            ), patch.object(
                svc.task_service, "create_task", side_effect=fake_create
            ):
                service = svc.DeskWatcherService(workspace)
                task = service.process_note(note)

            self.assertIsNotNone(task)
            self.assertEqual(created["title"], "查 trafilatura")
            self.assertEqual(created["source"], "desk")
            self.assertEqual(workspace.attached, [("m2", "task-1")])
            self.assertEqual(workspace.started, ["task-1"])
            # 便签已归档
            self.assertFalse(note.exists())
            self.assertTrue((desk / "done" / "查资料.md").exists())
            # 状态映射已登记
            loaded = desk_notes.load_state(state_path)
            self.assertEqual(
                desk_notes.pop_note_for_task(loaded, "task-1"), "查资料.md"
            )

    def test_empty_note_skipped(self) -> None:
        from personai.services import desk_watcher_service as svc

        with tempfile.TemporaryDirectory(prefix="desk_e2e_") as tmp:
            desk = Path(tmp)
            note = desk / "空.md"
            note.write_text("   \n", "utf-8")
            service = svc.DeskWatcherService(_FakeWorkspace())
            self.assertIsNone(service.process_note(note))
            self.assertTrue(note.exists())  # 留在原地，下一轮再看


if __name__ == "__main__":
    unittest.main()
