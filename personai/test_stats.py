"""统计聚合：分桶、时区换算、逻辑日边界与空数据回退。

用真实的 agent_sessions 建表/写入 API 播种（而不是自造最小表结构），
并通过临时替换 _now_iso 来控制时间——这样测的是真实的读写路径。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from personai.agent import sessions as agent_sessions
from personai import stats
from .config import get_personai_dir


def _iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class StatsHelpersTest(unittest.TestCase):
    """不碰数据库的纯函数部分。"""

    def test_local_logical_day_converts_utc_to_local(self) -> None:
        """UTC 时间戳必须换算到本地再分桶，否则东八区会偏 8 小时。"""
        moment = datetime(2026, 5, 1, 20, tzinfo=timezone.utc)
        expected = moment.astimezone()
        if expected.hour < 4:
            expected = expected - timedelta(days=1)
        self.assertEqual(
            stats._local_logical_day(_iso_utc(moment)),
            expected.strftime("%Y-%m-%d"),
        )

    def test_logical_day_before_cutoff_belongs_to_previous_day(self) -> None:
        """凌晨 4 点前的记录算前一天——与 diary.logical_day 同口径。"""
        local = datetime.now().astimezone().replace(
            hour=2, minute=30, second=0, microsecond=0
        )
        self.assertEqual(
            stats._local_logical_day(_iso_utc(local)),
            (local - timedelta(days=1)).strftime("%Y-%m-%d"),
        )

    def test_logical_day_after_cutoff_is_same_day(self) -> None:
        local = datetime.now().astimezone().replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        self.assertEqual(
            stats._local_logical_day(_iso_utc(local)),
            local.strftime("%Y-%m-%d"),
        )

    def test_bad_timestamp_returns_empty_not_raise(self) -> None:
        self.assertEqual(stats._local_logical_day(""), "")
        self.assertEqual(stats._local_logical_day("not-a-date"), "")

    def test_timestamp_without_timezone_treated_as_utc(self) -> None:
        self.assertEqual(
            stats._local_logical_day("2026-05-01T12:00:00"),
            stats._local_logical_day("2026-05-01T12:00:00Z"),
        )

    def test_day_bounds_returns_requested_number_of_labels(self) -> None:
        _start, labels = stats._day_bounds(7)
        self.assertEqual(len(labels), 7)
        self.assertEqual(labels, sorted(labels), "标签应由旧到新")
        self.assertEqual(labels[-1], stats._local_logical_day(_iso_utc(datetime.now().astimezone())))

    def test_day_bounds_start_is_on_the_cutoff_hour(self) -> None:
        start, _labels = stats._day_bounds(3)
        self.assertEqual(start.hour, 4)


class StatsOverviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_dir = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        # 触发真实建表迁移
        with agent_sessions._connect():
            pass
        self._db = get_personai_dir() / "agent-sessions.db"
        self._tool_seq = 0

    def tearDown(self) -> None:
        if self._old_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_dir
        self._tmp.cleanup()

    # ── 播种 ──

    def _make_session(self, moment: datetime, status: str = "completed") -> str:
        """在指定时刻建一个会话。会话创建时间由 _now_iso 决定，所以临时替换它。"""
        original = agent_sessions._now_iso
        agent_sessions._now_iso = lambda: _iso_utc(moment)
        try:
            session = agent_sessions.create_session(kind="task", title="t")
        finally:
            agent_sessions._now_iso = original
        session_id = session["id"]
        if status != "running":
            with agent_sessions._write_lock, agent_sessions._connect() as conn:
                conn.execute(
                    "UPDATE agent_sessions SET status=? WHERE id=?", (status, session_id)
                )
        return session_id

    def _add_message(self, session_id: str, moment: datetime) -> None:
        original = agent_sessions._now_iso
        agent_sessions._now_iso = lambda: _iso_utc(moment)
        try:
            agent_sessions.append_message(session_id, role="user", kind="text", content="hi")
        finally:
            agent_sessions._now_iso = original

    def _add_tool(
        self, session_id: str, moment: datetime, *, name: str, status: str, duration: int
    ) -> None:
        """先建真实 turn 再写工具行——工具表对 turn_id 有外键约束。"""
        original = agent_sessions._now_iso
        agent_sessions._now_iso = lambda: _iso_utc(moment)
        try:
            turn = agent_sessions.start_turn(session_id)
        finally:
            agent_sessions._now_iso = original
        self.assertIsNotNone(turn, "建 turn 失败，无法写入工具行")
        stamp = _iso_utc(moment)
        self._tool_seq += 1
        with agent_sessions._write_lock, agent_sessions._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_tool_executions
                    (id, session_id, turn_id, call_id, tool_name, round_number, status,
                     duration_ms, created_at, updated_at, completed_at)
                VALUES (?, ?, ?, '', ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    f"exec-{self._tool_seq}",
                    session_id,
                    turn["id"],
                    name,
                    status,
                    duration,
                    stamp,
                    stamp,
                    stamp,
                ),
            )

    def _add_evaluation(self, session_id: str, moment: datetime, status: str) -> None:
        """用真实的 begin() 建表（建表只在写路径发生），再改状态到目标值。"""
        from personai.agent import evaluation as agent_evaluation

        begun = agent_evaluation.begin(session_id)
        self.assertTrue(begun.get("ok"), f"开验收失败: {begun}")
        stamp = _iso_utc(moment)
        with agent_sessions._write_lock, agent_sessions._connect() as conn:
            conn.execute(
                "UPDATE agent_session_evaluations SET status=?, created_at=?, updated_at=? "
                "WHERE session_id=?",
                (status, stamp, stamp, session_id),
            )
        with agent_sessions._write_lock, agent_sessions._connect() as conn:
            row = conn.execute(
                "SELECT status FROM agent_session_evaluations WHERE session_id=?",
                (session_id,),
            ).fetchone()
        self.assertIsNotNone(row, "验收记录未落库")

    # ── 断言 ──

    def test_empty_db_returns_zero_structure_without_raising(self) -> None:
        """没有数据时也要给出完整结构，仪表盘才能正常渲染空态。"""
        result = stats.stats_overview(days=7)
        self.assertEqual(len(result["series"]), 7)
        self.assertEqual(result["totals"]["sessions"], 0)
        self.assertEqual(result["tools"], [])
        self.assertEqual(result["evaluations"]["total"], 0)
        for key in ("accepted", "rejected", "blocked", "evaluating", "total"):
            self.assertIn(key, result["evaluations"])

    def test_missing_evaluation_table_does_not_zero_other_sections(self) -> None:
        """回归锁：验收表的建表只在写路径发生，新装数据目录里它还不存在。

        此前整体聚合共用一个 try，缺一张表会把会话/消息/工具也一起吞成 0，
        表现为「统计全是 0」而不是「暂时没有验收数据」。
        """
        session_id = self._make_session(datetime.now().astimezone())
        self._add_message(session_id, datetime.now().astimezone())
        with agent_sessions._write_lock, agent_sessions._connect() as conn:
            conn.execute("DROP TABLE IF EXISTS agent_session_evaluations")

        result = stats.stats_overview(days=7)
        self.assertEqual(result["totals"]["sessions"], 1)
        self.assertEqual(result["totals"]["messages"], 1)
        self.assertEqual(result["evaluations"]["total"], 0)
        self.assertIn("accepted", result["evaluations"])

    def test_totals_and_series_bucket_correctly(self) -> None:
        now = datetime.now().astimezone()
        today = now.replace(hour=10, minute=0, second=0, microsecond=0)
        yesterday = today - timedelta(days=1)
        old_session = self._make_session(yesterday)
        new_session = self._make_session(today)
        for _ in range(3):
            self._add_message(new_session, today)
        self._add_tool(new_session, today, name="web_search", status="completed", duration=100)
        self._add_tool(new_session, today, name="web_search", status="failed", duration=300)

        result = stats.stats_overview(days=3)
        self.assertEqual(result["totals"]["sessions"], 2)
        self.assertEqual(result["totals"]["messages"], 3)
        self.assertEqual(result["totals"]["toolCalls"], 2)
        self.assertEqual(result["totals"]["toolFailures"], 1)
        self.assertTrue(old_session and new_session)

        by_day = {bucket["day"]: bucket for bucket in result["series"]}
        self.assertEqual(by_day[today.strftime("%Y-%m-%d")]["messages"], 3)
        self.assertEqual(by_day[today.strftime("%Y-%m-%d")]["toolCalls"], 2)
        self.assertEqual(by_day[yesterday.strftime("%Y-%m-%d")]["sessions"], 1)

    def test_series_is_gapless_and_oldest_first(self) -> None:
        self._make_session(datetime.now().astimezone())
        result = stats.stats_overview(days=5)
        days = [bucket["day"] for bucket in result["series"]]
        self.assertEqual(len(days), 5)
        self.assertEqual(days, sorted(days))
        # 中间空档也要有零值桶，否则折线会连线到未来日期
        self.assertTrue(all("sessions" in bucket for bucket in result["series"]))

    def test_tool_breakdown_counts_and_averages(self) -> None:
        session_id = self._make_session(datetime.now().astimezone())
        now = datetime.now().astimezone()
        self._add_tool(session_id, now, name="web_search", status="completed", duration=100)
        self._add_tool(session_id, now, name="web_search", status="failed", duration=300)
        result = stats.stats_overview(days=3)
        search = next(t for t in result["tools"] if t["toolName"] == "web_search")
        self.assertEqual(search["runs"], 2)
        self.assertEqual(search["failures"], 1)
        self.assertEqual(search["avgDurationMs"], 200)

    def test_tool_breakdown_sorted_by_runs_desc(self) -> None:
        session_id = self._make_session(datetime.now().astimezone())
        now = datetime.now().astimezone()
        for _ in range(3):
            self._add_tool(session_id, now, name="busy", status="completed", duration=10)
        self._add_tool(session_id, now, name="quiet", status="completed", duration=10)
        runs = [t["runs"] for t in stats.stats_overview(days=3)["tools"]]
        self.assertEqual(runs, sorted(runs, reverse=True))

    def test_evaluations_split_by_status(self) -> None:
        session_id = self._make_session(datetime.now().astimezone(), status="completed")
        now = datetime.now().astimezone()
        self._add_evaluation(session_id, now, "accepted")
        result = stats.stats_overview(days=3)
        self.assertEqual(result["evaluations"]["accepted"], 1)
        self.assertEqual(result["evaluations"]["total"], 1)

    def test_days_is_clamped_to_sane_range(self) -> None:
        """过大窗口会全表扫描，必须夹住。"""
        self.assertLessEqual(stats.stats_overview(days=100000)["days"], stats.MAX_DAYS)
        self.assertGreaterEqual(stats.stats_overview(days=0)["days"], 1)

    def test_generated_at_is_present(self) -> None:
        self.assertTrue(stats.stats_overview(days=1)["generatedAt"])

    def test_window_excludes_data_older_than_requested(self) -> None:
        """窗口外的记录不应计入总数。"""
        now = datetime.now().astimezone()
        self._make_session(now)
        stale = self._make_session(now - timedelta(days=200))
        # 老记录的 created_at 超出窗口，不该出现在 7 天视图里
        self.assertEqual(stats.stats_overview(days=7)["totals"]["sessions"], 1)
        self.assertTrue(stale)

    def test_stats_does_not_write_to_db(self) -> None:
        """读路径绝不建表/写库——这是本仓库的既有铁律（会引发自锁）。"""
        session_id = self._make_session(datetime.now().astimezone())
        self._add_message(session_id, datetime.now().astimezone())
        conn = sqlite3.connect(self._db)
        before = conn.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0]
        conn.close()
        stats.stats_overview(days=7)
        conn = sqlite3.connect(self._db)
        after = conn.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0]
        conn.close()
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
