"""日记单测：逻辑日界线、PII 清洗、素材收集/渲染、生成与跳过条件。

不调真模型、不碰真数据目录：provider 与各素材源全部 patch，落盘走临时目录。
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from personai import diary


class LogicalDayTest(unittest.TestCase):
    def test_before_cutoff_is_previous_day(self) -> None:
        # 熬夜到凌晨 2 点仍算前一天
        self.assertEqual(diary.logical_day(datetime(2026, 8, 5, 2, 30)), "2026-08-04")
        self.assertEqual(diary.logical_day(datetime(2026, 8, 5, 3, 59)), "2026-08-04")

    def test_after_cutoff_is_same_day(self) -> None:
        self.assertEqual(diary.logical_day(datetime(2026, 8, 5, 4, 0)), "2026-08-05")
        self.assertEqual(diary.logical_day(datetime(2026, 8, 5, 23, 0)), "2026-08-05")

    def test_range_is_4am_to_4am(self) -> None:
        start, end = diary.logical_day_range("2026-08-04")
        self.assertEqual(start, datetime(2026, 8, 4, 4, 0))
        self.assertEqual(end, datetime(2026, 8, 5, 4, 0))


class ScrubPiiTest(unittest.TestCase):
    def test_email_phone_ip(self) -> None:
        self.assertIn("[邮箱]", diary.scrub_pii("联系 me@example.com"))
        self.assertIn("[手机号]", diary.scrub_pii("手机 13812345678"))
        self.assertIn("[IP]", diary.scrub_pii("连 192.168.1.50"))

    def test_secrets(self) -> None:
        self.assertIn("[密钥]", diary.scrub_pii("key sk-abc123def456ghi789"))
        self.assertIn("[哈希]", diary.scrub_pii("5d41402abc4b2a76b9719d911017c592"))

    def test_windows_path_keeps_only_filename(self) -> None:
        scrubbed = diary.scrub_pii("看 " + chr(67) + ":\\Users\\Administrator\\x\\a.txt")
        self.assertNotIn("Administrator", scrubbed)
        self.assertIn("a.txt", scrubbed)

    def test_unix_home_path(self) -> None:
        self.assertNotIn("alice", diary.scrub_pii("/home/alice/notes"))

    def test_plain_text_untouched(self) -> None:
        self.assertEqual(diary.scrub_pii("今天修好了语音打断"), "今天修好了语音打断")


class MaterialTest(unittest.TestCase):
    _DAY = "2026-08-04"

    def _in_day(self) -> str:
        return "2026-08-04T15:00:00"

    def _out_of_day(self) -> str:
        return "2026-08-01T15:00:00"

    def test_collects_only_in_range(self) -> None:
        tasks = [
            {"title": "改语音", "status": "done", "updatedAt": self._in_day()},
            {"title": "老任务", "status": "done", "updatedAt": self._out_of_day()},
        ]
        with patch("personai.task_service.list_tasks", return_value=tasks), patch(
            "personai.decision_cards.list_cards", return_value=[]
        ), patch(
            "personai.agent_session_service.list_session_cards", return_value=[]
        ), patch(
            "personai.growth.list_reflections", return_value=[]
        ):
            material = diary.collect_material(self._DAY)
        self.assertEqual(len(material["tasks"]), 1)
        self.assertIn("改语音", material["tasks"][0])

    def test_source_failure_is_skipped(self) -> None:
        with patch(
            "personai.task_service.list_tasks", side_effect=RuntimeError("坏了")
        ), patch("personai.decision_cards.list_cards", return_value=[]), patch(
            "personai.agent_session_service.list_session_cards", return_value=[]
        ), patch(
            "personai.growth.list_reflections", return_value=[]
        ):
            material = diary.collect_material(self._DAY)
        self.assertTrue(diary.material_is_empty(material))

    def test_empty_detection(self) -> None:
        self.assertTrue(diary.material_is_empty({"tasks": [], "cards": []}))
        self.assertFalse(diary.material_is_empty({"tasks": ["x"], "cards": []}))

    def test_render_scrubs_and_labels(self) -> None:
        material = {
            "tasks": ["完成：联系 me@example.com"],
            "cards": [],
            "sessions": [],
            "reflections": [],
        }
        rendered = diary.render_material(material)
        self.assertIn("今天的任务", rendered)
        self.assertIn("[邮箱]", rendered)
        self.assertNotIn("me@example.com", rendered)


class WriteDiaryTest(unittest.TestCase):
    _DAY = "2026-08-04"

    def _patched(self, tmp: Path, material: dict, reply: str = "今天挺充实。"):
        return (
            patch.object(diary, "_diary_dir", return_value=tmp),
            patch.object(diary, "collect_material", return_value=material),
            patch("personai.provider_client.complete_chat", return_value=reply),
        )

    def test_writes_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            material = {"tasks": ["完成：改语音"], "cards": [], "sessions": [], "reflections": []}
            p1, p2, p3 = self._patched(tmp, material)
            with p1, p2, p3:
                path = diary.write_diary(self._DAY)
            self.assertIsNotNone(path)
            assert path is not None
            text = path.read_text("utf-8")
            self.assertIn(self._DAY, text)
            self.assertIn("今天挺充实", text)

    def test_skips_when_material_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            empty = {"tasks": [], "cards": [], "sessions": [], "reflections": []}
            p1, p2, p3 = self._patched(tmp, empty)
            with p1, p2, p3:
                self.assertIsNone(diary.write_diary(self._DAY))

    def test_skips_when_exists_unless_forced(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / f"{self._DAY}.md").write_text("旧日记", "utf-8")
            material = {"tasks": ["x"], "cards": [], "sessions": [], "reflections": []}
            p1, p2, p3 = self._patched(tmp, material, reply="新日记")
            with p1, p2, p3:
                self.assertIsNone(diary.write_diary(self._DAY))
            p1, p2, p3 = self._patched(tmp, material, reply="新日记")
            with p1, p2, p3:
                self.assertIsNotNone(diary.write_diary(self._DAY, force=True))
            self.assertIn("新日记", (tmp / f"{self._DAY}.md").read_text("utf-8"))

    def test_model_failure_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            material = {"tasks": ["x"], "cards": [], "sessions": [], "reflections": []}
            with patch.object(diary, "_diary_dir", return_value=tmp), patch.object(
                diary, "collect_material", return_value=material
            ), patch(
                "personai.provider_client.complete_chat",
                side_effect=RuntimeError("模型挂了"),
            ):
                self.assertIsNone(diary.write_diary(self._DAY))

    def test_empty_reply_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            material = {"tasks": ["x"], "cards": [], "sessions": [], "reflections": []}
            p1, p2, p3 = self._patched(tmp, material, reply="   ")
            with p1, p2, p3:
                self.assertIsNone(diary.write_diary(self._DAY))


class PromptTest(unittest.TestCase):
    def test_prompt_forbids_ledger_tone(self) -> None:
        prompt = diary.build_diary_prompt()
        self.assertIn("第一人称", prompt)
        self.assertIn("台账", prompt)
        self.assertIn("占位符", prompt)


if __name__ == "__main__":
    unittest.main()
