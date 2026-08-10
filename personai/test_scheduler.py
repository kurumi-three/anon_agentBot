"""定时任务单测：规范化、到点判定（含错过不堆积）、动作分派、通知服务。"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai import scheduled_tasks as st  # noqa: E402
from personai.services import notification_service as ns  # noqa: E402


class NormalizeTest(unittest.TestCase):
    def test_daily_defaults(self) -> None:
        job = st.normalize_job({"name": "早报", "schedule": {"kind": "daily"}})
        assert job is not None
        self.assertEqual(job["schedule"]["at"], "09:00")
        self.assertEqual(job["action"]["kind"], "notify")
        self.assertTrue(job["enabled"])
        self.assertTrue(job["id"])

    def test_hhmm_parsed_and_clamped(self) -> None:
        job = st.normalize_job({"schedule": {"kind": "daily", "at": "26:99"}})
        assert job is not None
        self.assertEqual(job["schedule"]["at"], "23:59")

    def test_interval_clamped(self) -> None:
        job = st.normalize_job({"schedule": {"kind": "interval", "everyMinutes": 1}})
        assert job is not None
        self.assertEqual(job["schedule"]["everyMinutes"], 5)

    def test_unknown_kinds_fall_back(self) -> None:
        job = st.normalize_job(
            {"schedule": {"kind": "cron"}, "action": {"kind": "rm -rf"}}
        )
        assert job is not None
        self.assertEqual(job["schedule"]["kind"], "daily")
        self.assertEqual(job["action"]["kind"], "notify")

    def test_task_action_fields(self) -> None:
        job = st.normalize_job(
            {
                "schedule": {"kind": "daily", "at": "08:00"},
                "action": {
                    "kind": "task",
                    "title": "整理知识库",
                    "desc": "把决策卡归档",
                    "memberIds": ["m1", "", "m2"],
                },
            }
        )
        assert job is not None
        self.assertEqual(job["action"]["memberIds"], ["m1", "m2"])

    def test_garbage_returns_none(self) -> None:
        self.assertIsNone(st.normalize_job("不是字典"))


class DueTest(unittest.TestCase):
    def _daily(self, at: str, last: str = "") -> dict:
        job = st.normalize_job(
            {"schedule": {"kind": "daily", "at": at}, "lastRunAt": last}
        )
        assert job is not None
        return job

    def test_not_due_before_time(self) -> None:
        job = self._daily("22:00")
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 4, 21, 0)))

    def test_due_after_time(self) -> None:
        job = self._daily("22:00")
        self.assertTrue(st.job_due(job, now=datetime(2026, 8, 4, 22, 1)))

    def test_not_due_twice_same_day(self) -> None:
        job = self._daily("22:00", last="2026-08-04T22:00:30")
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 4, 23, 0)))

    def test_due_again_next_day(self) -> None:
        job = self._daily("22:00", last="2026-08-04T22:00:30")
        self.assertTrue(st.job_due(job, now=datetime(2026, 8, 5, 22, 5)))

    def test_missed_too_long_not_caught_up(self) -> None:
        # 关机一整天再开机：早已错过的班次不补跑
        job = self._daily("09:00")
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 4, 20, 0)))

    def test_missed_within_window_catches_up(self) -> None:
        job = self._daily("09:00")
        self.assertTrue(st.job_due(job, now=datetime(2026, 8, 4, 10, 0)))

    def test_disabled_never_due(self) -> None:
        job = self._daily("09:00")
        job["enabled"] = False
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 4, 9, 30)))

    def test_interval_waits_full_period_first(self) -> None:
        job = st.normalize_job({"schedule": {"kind": "interval", "everyMinutes": 30}})
        assert job is not None
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 4, 12, 0)))

    def test_interval_due_after_period(self) -> None:
        now = datetime(2026, 8, 4, 12, 0)
        job = st.normalize_job(
            {
                "schedule": {"kind": "interval", "everyMinutes": 30},
                "lastRunAt": (now - timedelta(minutes=31)).isoformat(),
            }
        )
        assert job is not None
        self.assertTrue(st.job_due(job, now=now))

    def test_due_jobs_filters(self) -> None:
        jobs = [self._daily("08:00"), self._daily("23:00")]
        due = st.due_jobs(jobs, now=datetime(2026, 8, 4, 8, 30))
        self.assertEqual(len(due), 1)


class WeeklyDueTest(unittest.TestCase):
    """每周某天：只在那天判定，其余同 daily。2026-08-10 是周一。"""

    def _weekly(self, weekday: int = 0, at: str = "10:00", last: str = "") -> dict:
        job = st.normalize_job(
            {
                "schedule": {"kind": "weekly", "weekday": weekday, "at": at},
                "lastRunAt": last,
            }
        )
        assert job is not None
        return job

    def test_normalized_shape(self) -> None:
        job = self._weekly()
        self.assertEqual(job["schedule"]["kind"], "weekly")
        self.assertEqual(job["schedule"]["weekday"], 0)
        self.assertEqual(job["schedule"]["at"], "10:00")

    def test_due_on_target_day(self) -> None:
        self.assertTrue(st.job_due(self._weekly(), now=datetime(2026, 8, 10, 10, 1)))

    def test_not_due_before_time(self) -> None:
        self.assertFalse(st.job_due(self._weekly(), now=datetime(2026, 8, 10, 9, 59)))

    def test_not_due_other_weekday(self) -> None:
        for day_offset in range(1, 7):
            when = datetime(2026, 8, 10 + day_offset, 10, 1)
            self.assertFalse(st.job_due(self._weekly(), now=when), when.strftime("%a"))

    def test_not_due_twice_same_day(self) -> None:
        job = self._weekly(last="2026-08-10T10:00:30")
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 10, 11, 0)))

    def test_due_again_next_week(self) -> None:
        job = self._weekly(last="2026-08-10T10:00:30")
        self.assertTrue(st.job_due(job, now=datetime(2026, 8, 17, 10, 1)))

    def test_missed_too_long_skipped(self) -> None:
        self.assertFalse(st.job_due(self._weekly(), now=datetime(2026, 8, 10, 13, 0)))

    def test_sunday_is_six(self) -> None:
        # 2026-08-16 是周日
        job = self._weekly(weekday=6)
        self.assertTrue(st.job_due(job, now=datetime(2026, 8, 16, 10, 1)))
        self.assertFalse(st.job_due(job, now=datetime(2026, 8, 10, 10, 1)))

    def test_weekday_clamped(self) -> None:
        job = st.normalize_job(
            {"schedule": {"kind": "weekly", "weekday": 99, "at": "10:00"}}
        )
        assert job is not None
        self.assertEqual(job["schedule"]["weekday"], 6)

    def test_bad_weekday_defaults_monday(self) -> None:
        job = st.normalize_job(
            {"schedule": {"kind": "weekly", "weekday": "周一", "at": "10:00"}}
        )
        assert job is not None
        self.assertEqual(job["schedule"]["weekday"], 0)


class StoreTest(unittest.TestCase):
    def test_add_remove_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "jobs.json"
            job = st.add_job(
                "喝水", {"kind": "interval", "everyMinutes": 60},
                {"kind": "notify", "title": "喝水", "body": "起来动一下"},
                path=path,
            )
            assert job is not None
            self.assertEqual(len(st.load_jobs(path)), 1)
            st.record_run(job["id"], now=datetime(2026, 8, 4, 12, 0), path=path)
            self.assertTrue(st.load_jobs(path)[0]["lastRunAt"])
            self.assertTrue(st.remove_job(job["id"], path=path))
            self.assertEqual(st.load_jobs(path), [])

    def test_corrupt_store_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "jobs.json"
            path.write_text("不是 json", "utf-8")
            self.assertEqual(st.load_jobs(path), [])

    def test_default_jobs_are_diary(self) -> None:
        jobs = st.default_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["action"]["kind"], "diary")


class NotificationTest(unittest.TestCase):
    def setUp(self) -> None:
        ns.reset_for_tests()

    def tearDown(self) -> None:
        ns.reset_for_tests()

    def test_no_tray_returns_false(self) -> None:
        with patch.object(ns, "load_app_config", return_value={}):
            self.assertFalse(ns.notify("标题", "正文"))

    def test_sends_via_tray(self) -> None:
        sent: list[tuple[str, str]] = []

        class _Tray:
            def show_message(self, title: str, body: str = "") -> None:
                sent.append((title, body))

        ns.register_tray(_Tray())
        with patch.object(ns, "load_app_config", return_value={}):
            self.assertTrue(ns.notify("日记写好了", "存在 x.md"))
        self.assertEqual(sent, [("日记写好了", "存在 x.md")])

    def test_disabled_blocks_unless_forced(self) -> None:
        sent: list = []

        class _Tray:
            def show_message(self, title: str, body: str = "") -> None:
                sent.append(title)

        ns.register_tray(_Tray())
        cfg = {"notifications": {"enabled": False}}
        with patch.object(ns, "load_app_config", return_value=cfg):
            self.assertFalse(ns.notify("被拦下", ""))
            self.assertTrue(ns.notify("强制发出", "", force=True))
        self.assertEqual(sent, ["强制发出"])

    def test_long_text_clipped(self) -> None:
        sent: list[tuple[str, str]] = []

        class _Tray:
            def show_message(self, title: str, body: str = "") -> None:
                sent.append((title, body))

        ns.register_tray(_Tray())
        with patch.object(ns, "load_app_config", return_value={}):
            ns.notify("标" * 200, "正" * 500)
        self.assertLessEqual(len(sent[0][0]), 64)
        self.assertLessEqual(len(sent[0][1]), 240)

    def test_tray_exception_swallowed(self) -> None:
        class _Tray:
            def show_message(self, title: str, body: str = "") -> None:
                raise RuntimeError("托盘炸了")

        ns.register_tray(_Tray())
        with patch.object(ns, "load_app_config", return_value={}):
            self.assertFalse(ns.notify("x", "y"))


class DispatchTest(unittest.TestCase):
    """动作分派：notify 直接发、diary 起线程、task 建卡开工。"""

    def _service(self, workspace=None):
        from personai.services.scheduler_service import SchedulerService

        return SchedulerService(workspace)

    def test_notify_action(self) -> None:
        service = self._service()
        with patch(
            "personai.services.notification_service.notify", return_value=True
        ) as mock_notify:
            service.run_job(
                {
                    "id": "j1",
                    "name": "喝水",
                    "action": {"kind": "notify", "title": "喝水", "body": "动一下"},
                }
            )
        mock_notify.assert_called_once()

    def test_task_action_creates_and_starts(self) -> None:
        class _Workspace:
            def __init__(self) -> None:
                self.attached: list = []
                self.started: list = []

            def attach_member_to_task(self, member_id: str, task_id: str) -> bool:
                self.attached.append((member_id, task_id))
                return True

            def start_canvas_task(self, task_id: str) -> bool:
                self.started.append(task_id)
                return True

        workspace = _Workspace()
        service = self._service(workspace)
        with patch(
            "personai.task_service.create_task",
            return_value={"id": "task-9", "title": "整理"},
        ), patch(
            "personai.members.list_members", return_value=[{"id": "m1", "name": "甲"}]
        ), patch(
            "personai.members.get_member", return_value={"id": "m1"}
        ):
            service.run_job(
                {
                    "id": "j2",
                    "name": "整理知识库",
                    "action": {"kind": "task", "title": "整理", "desc": "归档"},
                }
            )
        self.assertEqual(workspace.attached, [("m1", "task-9")])
        self.assertEqual(workspace.started, ["task-9"])

    def test_task_action_without_workspace_is_safe(self) -> None:
        service = self._service(None)
        service.run_job({"id": "j3", "name": "x", "action": {"kind": "task"}})

    def test_tick_respects_disabled(self) -> None:
        from personai.services import scheduler_service as ss

        service = self._service()
        with patch.object(ss, "_scheduler_enabled", return_value=False), patch.object(
            ss.scheduled_tasks, "due_jobs", side_effect=AssertionError("不该往下走")
        ):
            service._tick()

    def test_tick_records_before_running(self) -> None:
        from personai.services import scheduler_service as ss

        service = self._service()
        order: list[str] = []
        job = {"id": "j4", "name": "喝水", "action": {"kind": "notify"}}
        with patch.object(ss, "_scheduler_enabled", return_value=True), patch.object(
            ss.scheduled_tasks, "due_jobs", return_value=[job]
        ), patch.object(
            ss.scheduled_tasks, "record_run", side_effect=lambda *a, **k: order.append("record")
        ), patch(
            "personai.services.notification_service.notify",
            side_effect=lambda *a, **k: order.append("run") or True,
        ):
            service._tick()
        self.assertEqual(order, ["record", "run"])


if __name__ == "__main__":
    unittest.main()
