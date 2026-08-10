"""定时任务工具单测：门控、时间解析、四种动作、删除匹配、确认问法。

存储走临时文件（patch _store_path），不碰真实任务清单。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai import scheduled_tasks
from personai.tools import schedule as sched
from personai.tools import voice_confirm
from personai.tools.policy import ScheduleConfig, load_schedule_config
from personai.tools.registry import ToolRegistry


class _TempStore:
    """把 scheduled_tasks 的存储指到临时文件。"""

    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory(prefix="sched_tool_")
        self.path = Path(self._tmp.name) / "jobs.json"
        self._patch = patch.object(
            scheduled_tasks, "_store_path", return_value=self.path
        )
        self._patch.start()
        self._cfg = patch.object(
            sched, "load_schedule_config", return_value=ScheduleConfig(enabled=True)
        )
        self._cfg.start()
        return self.path

    def __exit__(self, *exc: object) -> None:
        self._cfg.stop()
        self._patch.stop()
        self._tmp.cleanup()


class GateTest(unittest.TestCase):
    def test_disabled_rejects_all(self) -> None:
        with patch.object(
            sched, "load_schedule_config", return_value=ScheduleConfig(enabled=False)
        ):
            self.assertFalse(sched.tool_list_scheduled_jobs({}).ok)
            self.assertFalse(
                sched.tool_create_scheduled_job({"action": "diary", "at": "10:00"}).ok
            )
            self.assertFalse(sched.tool_remove_scheduled_job({"name": "x"}).ok)

    def test_policy_default_off(self) -> None:
        self.assertFalse(load_schedule_config({}).enabled)
        self.assertTrue(
            load_schedule_config({"tools": {"schedule": {"enabled": True}}}).enabled
        )


class CreateTest(unittest.TestCase):
    def test_github_trending_daily(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "github_trending", "at": "10:00"}
            )
            self.assertTrue(result.ok, result.error)
            self.assertIn("每天 10:00", result.content)
            jobs = scheduled_tasks.load_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["action"]["kind"], "github_trending")
        self.assertEqual(jobs[0]["schedule"]["at"], "10:00")

    def test_github_trending_with_filters(self) -> None:
        with _TempStore():
            sched.tool_create_scheduled_job(
                {
                    "action": "github_trending",
                    "at": "09:30",
                    "language": "rust",
                    "days": 3,
                    "min_stars": 200,
                    "count": 3,
                }
            )
            action = scheduled_tasks.load_jobs()[0]["action"]
        self.assertEqual(action["language"], "rust")
        self.assertEqual(action["days"], 3)
        self.assertEqual(action["minStars"], 200)
        self.assertEqual(action["count"], 3)

    def test_notify_interval(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "notify", "every_minutes": 120, "title": "喝水"}
            )
            self.assertTrue(result.ok, result.error)
            self.assertIn("每 120 分钟", result.content)
            job = scheduled_tasks.load_jobs()[0]
        self.assertEqual(job["schedule"]["kind"], "interval")
        self.assertEqual(job["action"]["title"], "喝水")

    def test_notify_requires_title(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "notify", "at": "10:00"}
            )
        self.assertFalse(result.ok)
        self.assertIn("title", result.error)

    def test_task_requires_title(self) -> None:
        with _TempStore():
            self.assertFalse(
                sched.tool_create_scheduled_job({"action": "task", "at": "10:00"}).ok
            )

    def test_diary_needs_no_extras(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "diary", "at": "23:00"}
            )
        self.assertTrue(result.ok, result.error)

    def test_missing_time_rejected(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job({"action": "diary"})
        self.assertFalse(result.ok)
        self.assertIn("every_minutes", result.error)

    def test_bad_at_format_rejected(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "diary", "at": "早上十点"}
            )
        self.assertFalse(result.ok)

    def test_unknown_action_rejected(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "rm -rf", "at": "10:00"}
            )
        self.assertFalse(result.ok)
        self.assertIn("只支持", result.error)

    def test_auto_name(self) -> None:
        with _TempStore():
            sched.tool_create_scheduled_job({"action": "github_trending", "at": "10:00"})
            self.assertEqual(
                scheduled_tasks.load_jobs()[0]["name"], "GitHub 热门速报"
            )

    def test_github_study_weekly(self) -> None:
        """每周一精读：不该被当成 task 要 title（曾经的 fall-through bug）。"""
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "github_study", "at": "10:00", "weekday": 0}
            )
            self.assertTrue(result.ok, result.error)
            self.assertIn("每周一 10:00", result.content)
            job = scheduled_tasks.load_jobs()[0]
        self.assertEqual(job["action"]["kind"], "github_study")
        self.assertEqual(job["schedule"]["kind"], "weekly")
        self.assertEqual(job["schedule"]["weekday"], 0)
        self.assertEqual(job["name"], "GitHub 项目精读")

    def test_weekday_out_of_range_rejected(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "diary", "at": "10:00", "weekday": 9}
            )
        self.assertFalse(result.ok)
        self.assertIn("0-6", result.error)

    def test_weekday_non_integer_rejected(self) -> None:
        with _TempStore():
            result = sched.tool_create_scheduled_job(
                {"action": "diary", "at": "10:00", "weekday": "周一"}
            )
        self.assertFalse(result.ok)

    def test_job_cap(self) -> None:
        with _TempStore():
            for i in range(sched.MAX_JOBS):
                sched.tool_create_scheduled_job(
                    {"action": "notify", "at": "10:00", "title": f"t{i}"}
                )
            result = sched.tool_create_scheduled_job(
                {"action": "notify", "at": "10:00", "title": "多的"}
            )
        self.assertFalse(result.ok)
        self.assertIn("上限", result.error)


class ListRemoveTest(unittest.TestCase):
    def test_list_empty_and_populated(self) -> None:
        with _TempStore():
            self.assertIn("没有任何定时任务", sched.tool_list_scheduled_jobs({}).content)
            sched.tool_create_scheduled_job({"action": "github_trending", "at": "10:00"})
            listed = sched.tool_list_scheduled_jobs({}).content
        self.assertIn("每天 10:00", listed)
        self.assertIn("GitHub", listed)

    def test_remove_by_name_fragment(self) -> None:
        with _TempStore():
            sched.tool_create_scheduled_job({"action": "github_trending", "at": "10:00"})
            result = sched.tool_remove_scheduled_job({"name": "GitHub"})
            self.assertTrue(result.ok, result.error)
            self.assertEqual(scheduled_tasks.load_jobs(), [])

    def test_remove_by_id(self) -> None:
        with _TempStore():
            sched.tool_create_scheduled_job({"action": "diary", "at": "23:00"})
            job_id = scheduled_tasks.load_jobs()[0]["id"]
            self.assertTrue(sched.tool_remove_scheduled_job({"job_id": job_id}).ok)

    def test_remove_ambiguous_asks_again(self) -> None:
        with _TempStore():
            sched.tool_create_scheduled_job(
                {"action": "notify", "at": "09:00", "title": "喝水", "name": "喝水提醒"}
            )
            sched.tool_create_scheduled_job(
                {"action": "notify", "at": "15:00", "title": "喝水", "name": "喝水提醒下午"}
            )
            result = sched.tool_remove_scheduled_job({"name": "喝水"})
        self.assertFalse(result.ok)
        self.assertIn("匹配到多条", result.error)

    def test_remove_unknown(self) -> None:
        with _TempStore():
            result = sched.tool_remove_scheduled_job({"name": "不存在的"})
        self.assertFalse(result.ok)

    def test_remove_needs_target(self) -> None:
        with _TempStore():
            self.assertFalse(sched.tool_remove_scheduled_job({}).ok)


class DescribeTest(unittest.TestCase):
    def test_daily_github(self) -> None:
        job = scheduled_tasks.normalize_job(
            {"schedule": {"kind": "daily", "at": "10:00"},
             "action": {"kind": "github_trending"}}
        )
        assert job is not None
        self.assertEqual(sched.describe_job(job), "每天 10:00 查 GitHub 热门项目")

    def test_interval_notify(self) -> None:
        job = scheduled_tasks.normalize_job(
            {"schedule": {"kind": "interval", "everyMinutes": 60},
             "action": {"kind": "notify", "title": "喝水"}}
        )
        assert job is not None
        self.assertIn("每 60 分钟", sched.describe_job(job))
        self.assertIn("喝水", sched.describe_job(job))

    def test_disabled_marked(self) -> None:
        job = scheduled_tasks.normalize_job(
            {"enabled": False, "schedule": {"kind": "daily", "at": "10:00"},
             "action": {"kind": "diary"}}
        )
        assert job is not None
        self.assertIn("已停用", sched.describe_job(job))


class ConfirmQuestionTest(unittest.TestCase):
    def test_create_question_reads_naturally(self) -> None:
        q = voice_confirm.build_confirm_question(
            {
                "action": {
                    "name": "create_scheduled_job",
                    "arguments": {"action": "github_trending", "at": "10:00"},
                }
            }
        )
        self.assertIn("每天 10:00", q)
        self.assertIn("GitHub", q)

    def test_create_interval_question(self) -> None:
        q = voice_confirm.build_confirm_question(
            {
                "action": {
                    "name": "create_scheduled_job",
                    "arguments": {"action": "notify", "every_minutes": 120},
                }
            }
        )
        self.assertIn("每 120 分钟", q)

    def test_remove_question(self) -> None:
        q = voice_confirm.build_confirm_question(
            {
                "action": {
                    "name": "remove_scheduled_job",
                    "arguments": {"name": "GitHub 热门速报"},
                }
            }
        )
        self.assertIn("GitHub 热门速报", q)
        self.assertIn("删", q)


class RegisterTest(unittest.TestCase):
    def _build(self, enabled: bool) -> ToolRegistry:
        reg = ToolRegistry()
        with patch.object(
            sched, "load_schedule_config", return_value=ScheduleConfig(enabled=enabled)
        ):
            sched.maybe_register_schedule_tools(reg)
        return reg

    def test_not_registered_when_disabled(self) -> None:
        reg = self._build(False)
        self.assertIsNone(reg.get("create_scheduled_job"))
        self.assertIsNone(reg.get("list_scheduled_jobs"))

    def test_registered_with_right_confirmation(self) -> None:
        reg = self._build(True)
        listing = reg.get("list_scheduled_jobs")
        create = reg.get("create_scheduled_job")
        remove = reg.get("remove_scheduled_job")
        self.assertIsNotNone(listing)
        assert listing is not None and create is not None and remove is not None
        # 只读的不要打断用户，写操作要确认
        self.assertFalse(listing.requires_confirmation)
        self.assertTrue(create.requires_confirmation)
        self.assertTrue(remove.requires_confirmation)


if __name__ == "__main__":
    unittest.main()
