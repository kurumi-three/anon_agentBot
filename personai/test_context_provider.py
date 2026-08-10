"""context_provider 隐私门与新鲜度门单测。

新鲜度门就是隐私门:监听关掉/暂停 → 快照不再更新 → 过期 → 不注入。
这是对用户的隐私承诺,此前无任何测试守护。全部走 PERSONAI_DATA_DIR
临时目录,不碰真实数据。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from personai import context_provider as cp


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class _TempDataDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()

    def _write(self, name: str, data: object) -> None:
        (self.data_dir / name).write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )


class VisionPrivacyGateTests(_TempDataDirTest):
    """屏幕摘要注入的隐私门:过期/无时间戳/损坏都必须拒绝注入。"""

    def test_fresh_snapshot_is_injected(self) -> None:
        self._write(
            "vision-context.json",
            {"capturedAt": _iso(datetime.now(timezone.utc)), "summary": "在写代码"},
        )
        ctx = cp.read_vision_context()
        self.assertIsNotNone(ctx)
        self.assertIn("在写代码", cp.format_vision_context_for_prompt(ctx))

    def test_stale_snapshot_is_rejected(self) -> None:
        # 隐私承诺核心:监听停了 → 文件不更新 → 过期即不注入
        old = datetime.now(timezone.utc) - timedelta(
            seconds=cp.VISION_FRESH_WINDOW_SECONDS + 60
        )
        self._write(
            "vision-context.json", {"capturedAt": _iso(old), "summary": "旧画面"}
        )
        self.assertIsNone(cp.read_vision_context())

    def test_missing_captured_at_is_rejected(self) -> None:
        # 没有时间戳的快照不许按「新鲜」放行——那是隐私门上的洞
        self._write("vision-context.json", {"summary": "无时间戳画面"})
        self.assertIsNone(cp.read_vision_context())

    def test_invalid_captured_at_is_rejected(self) -> None:
        self._write(
            "vision-context.json",
            {"capturedAt": "昨天下午", "summary": "坏时间戳"},
        )
        self.assertIsNone(cp.read_vision_context())

    def test_missing_or_corrupt_file_is_rejected(self) -> None:
        self.assertIsNone(cp.read_vision_context())
        (self.data_dir / "vision-context.json").write_text("{", encoding="utf-8")
        self.assertIsNone(cp.read_vision_context())
        self._write("vision-context.json", ["not", "a", "dict"])
        self.assertIsNone(cp.read_vision_context())

    def test_future_timestamp_clamps_age_to_zero(self) -> None:
        future = datetime.now(timezone.utc) + timedelta(seconds=120)
        self._write(
            "vision-context.json", {"capturedAt": _iso(future), "summary": "时钟漂移"}
        )
        ctx = cp.read_vision_context()
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["_ageSeconds"], 0.0)

    def test_empty_summary_renders_nothing(self) -> None:
        self._write(
            "vision-context.json",
            {"capturedAt": _iso(datetime.now(timezone.utc)), "summary": "  "},
        )
        ctx = cp.read_vision_context()
        self.assertIsNotNone(ctx)
        self.assertEqual(cp.format_vision_context_for_prompt(ctx), "")


class CodeContextGateTests(_TempDataDirTest):
    def test_stale_code_context_is_rejected(self) -> None:
        old = datetime.now(timezone.utc) - timedelta(
            seconds=cp.FRESH_WINDOW_SECONDS + 60
        )
        self._write(
            "code-context.json",
            {"capturedAt": _iso(old), "changedFiles": [{"relPath": "a.py"}]},
        )
        self.assertIsNone(cp.read_code_context())

    def test_fresh_code_context_renders_files_capped(self) -> None:
        files = [{"relPath": f"f{i}.py", "changeType": "modified"} for i in range(20)]
        self._write(
            "code-context.json",
            {
                "capturedAt": _iso(datetime.now(timezone.utc)),
                "projectName": "demo",
                "changedFiles": files,
            },
        )
        ctx = cp.read_code_context()
        self.assertIsNotNone(ctx)
        text = cp.format_code_context_for_prompt(ctx)
        self.assertIn("demo", text)
        self.assertIn("f0.py", text)
        self.assertIn(f"f{cp.MAX_FILES_IN_PROMPT - 1}.py", text)
        self.assertNotIn(f"f{cp.MAX_FILES_IN_PROMPT}.py", text)

    def test_empty_changed_files_renders_nothing(self) -> None:
        self._write(
            "code-context.json",
            {"capturedAt": _iso(datetime.now(timezone.utc)), "changedFiles": []},
        )
        ctx = cp.read_code_context()
        self.assertIsNotNone(ctx)
        self.assertEqual(cp.format_code_context_for_prompt(ctx), "")


class BuildContextSectionTests(_TempDataDirTest):
    def test_one_corrupt_path_does_not_break_the_other(self) -> None:
        (self.data_dir / "code-context.json").write_text("{{{", encoding="utf-8")
        self._write(
            "vision-context.json",
            {"capturedAt": _iso(datetime.now(timezone.utc)), "summary": "屏幕正常"},
        )
        section = cp.build_context_section()
        self.assertIn("屏幕正常", section)

    def test_nothing_fresh_returns_empty(self) -> None:
        self.assertEqual(cp.build_context_section(), "")


if __name__ == "__main__":
    unittest.main()
