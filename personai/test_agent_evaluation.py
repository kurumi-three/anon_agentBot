from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.agent import (
    evaluation as agent_evaluation,
    session_service as agent_session_service,
    sessions as agent_sessions,
)
from personai.agent.harness import HarnessRuntime
from personai.config import get_personai_dir


class AgentEvaluationTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        self.runtime = HarnessRuntime()

    def create_completed(self) -> dict:
        session = agent_sessions.create_session(
            kind="task", title="Review", agent_target_id="reviewer",
        )
        agent_sessions.set_session_status(session["id"], "completed")
        return session

    def test_evaluation_is_separate_from_execution_status(self) -> None:
        session = self.create_completed()
        result = self.runtime.begin_evaluation(
            session["id"],
            criteria=["Has evidence", {"id": "tests", "label": "Tests pass"}],
            evaluator_id="quality-gate",
        )
        self.assertTrue(result["ok"], result)
        evaluation = result["evaluation"]
        self.assertEqual(evaluation["status"], "evaluating")
        self.assertEqual([item["id"] for item in evaluation["criteria"]], ["criterion-1", "tests"])
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "completed")

        accepted = self.runtime.submit_evaluation(
            session["id"],
            status="accepted",
            results=[{"id": "tests", "passed": True}],
            summary="证据和测试均已核对",
            evaluator_id="quality-gate",
        )
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(accepted["evaluation"]["status"], "accepted")
        self.assertEqual(accepted["evaluation"]["summary"], "证据和测试均已核对")
        self.assertEqual(self.runtime.snapshot(session["id"])["status"], "completed")
        self.assertEqual(self.runtime.snapshot(session["id"])["evaluation"]["status"], "accepted")

    def test_snapshot_reads_evaluation_while_writer_waits_for_commit(self) -> None:
        session = self.create_completed()
        self.runtime.begin_evaluation(session["id"])
        path = get_personai_dir() / "agent-sessions.db"
        started, finished = threading.Event(), threading.Event()
        errors = []

        def writer():
            connection = sqlite3.connect(path, timeout=3)
            try:
                connection.execute("UPDATE agent_sessions SET status='running' WHERE id=?", (session["id"],))
                started.set()
                connection.commit()
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()
                finished.set()

        thread = threading.Thread(target=writer, daemon=True)
        try:
            with agent_sessions.read_snapshot():
                self.assertEqual(agent_sessions.get_session(session["id"])["status"], "completed")
                thread.start()
                self.assertTrue(started.wait(1))
                # Confirm the writer is actually blocking new readers, rather
                # than relying on a scheduler timing assumption.
                deadline = time.monotonic() + 1
                blocked = False
                while time.monotonic() < deadline:
                    probe = sqlite3.connect(path, timeout=0)
                    try:
                        probe.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()
                    except sqlite3.OperationalError:
                        blocked = True
                        break
                    finally:
                        probe.close()
                    threading.Event().wait(0.005)
                self.assertTrue(blocked)
                self.assertFalse(finished.is_set())
                # These reads must reuse the existing snapshot; a new read
                # connection would deadlock the pending writer and this thread.
                self.assertEqual(agent_evaluation.get(session["id"])["status"], "evaluating")
                self.assertEqual(len(agent_evaluation.list_history(session["id"])), 1)
        finally:
            if thread.ident is not None:
                thread.join(4)
        self.assertEqual(errors, [])
        self.assertTrue(finished.is_set())
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "running")

    def test_evaluation_requires_completed_execution_and_is_idempotent(self) -> None:
        session = agent_sessions.create_session(kind="task", agent_target_id="reviewer")
        pending = self.runtime.begin_evaluation(session["id"])
        self.assertFalse(pending["ok"])
        self.assertEqual(pending["reason"], "execution_not_completed")
        agent_sessions.set_session_status(session["id"], "completed")
        first = self.runtime.begin_evaluation(session["id"])
        second = self.runtime.begin_evaluation(session["id"])
        self.assertTrue(first["ok"])
        self.assertEqual(second["reason"], "already_started")
        self.assertEqual(first["evaluation"]["id"], second["evaluation"]["id"])

    def test_rejected_acceptance_does_not_fail_run(self) -> None:
        session = self.create_completed()
        self.assertTrue(self.runtime.begin_evaluation(session["id"])["ok"])
        result = self.runtime.submit_evaluation(
            session["id"], status="rejected", summary="缺少验收证据",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["evaluation"]["status"], "rejected")
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "completed")


    def _evaluation_table_exists(self) -> bool:
        conn = sqlite3.connect(get_personai_dir() / "agent-sessions.db")
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'agent_session_evaluations'"
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    def test_snapshot_reader_never_takes_a_write_lock(self) -> None:
        """Regression: reading a card must not create the acceptance table.

        The desktop snapshot reads every card inside agent_sessions' live read
        scope, and each card reads its evaluation. When that read also ran
        DDL, the fresh CREATE TABLE needed an exclusive lock the scope's own
        shared lock blocked — on the same thread, so no busy timeout could
        ever clear it: 10s of stall, then "database is locked", and the
        connection it had opened was leaked.
        """
        session = self.create_completed()
        started = time.monotonic()
        with agent_sessions.read_snapshot():
            # 真实顺序：作用域先读会话（持 SHARED），之后才读验收。
            agent_sessions.get_session(session["id"])
            self.assertIsNone(agent_evaluation.get(session["id"]))
            detail = agent_session_service.get_session_detail(session["id"])
            self.assertIsNone(detail["evaluation"])
            snapshot = agent_session_service.session_snapshot(recent_limit=60)
            self.assertTrue(snapshot["sessions"])
            self.assertIsNone(snapshot["sessions"][0]["evaluation"])
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0, "读路径等了写锁：仍在读取时建表")
        self.assertFalse(
            self._evaluation_table_exists(),
            "只读快照不应创建验收表",
        )

    def test_write_path_owns_the_schema_and_reads_stay_pure(self) -> None:
        session = self.create_completed()
        self.assertFalse(self._evaluation_table_exists())
        self.assertTrue(self.runtime.begin_evaluation(session["id"])["ok"])
        self.assertTrue(self._evaluation_table_exists())
        self.assertEqual(
            agent_evaluation.get(session["id"])["status"], "evaluating",
        )
        self.assertTrue(agent_evaluation.delete(session["id"]))
        # 读取不负责重建：没有记录就是没有记录。
        self.assertIsNone(agent_evaluation.get(session["id"]))

    # ── 版本关联：旧的「已通过」不能代表新一轮产出 ──

    def _complete_turn(self, session_id: str, content: str) -> None:
        turn = agent_sessions.start_turn(session_id, "reviewer", client_submit_id=content)
        agent_sessions.append_message(
            session_id, role="user", kind="prompt", content=f"ask {content}",
            agent_id="reviewer", turn_id=turn["id"],
        )
        agent_sessions.append_message(
            session_id, role="assistant", kind="assistant", content=content,
            agent_id="reviewer", turn_id=turn["id"],
        )
        agent_sessions.finish_turn(turn["id"])
        agent_sessions.finish_session(session_id, "completed")

    def test_verdict_is_bound_to_output_version_and_goes_stale_after_rerun(self) -> None:
        session = agent_sessions.create_session(
            kind="task", title="Review", agent_target_id="reviewer",
        )
        self._complete_turn(session["id"], "first result")
        self.assertTrue(self.runtime.begin_evaluation(session["id"], criteria=["有证据"])["ok"])
        accepted = self.runtime.submit_evaluation(
            session["id"], status="accepted", summary="第一版可以",
            results=[{"id": "criterion-1", "passed": True}],
        )
        self.assertTrue(accepted["ok"])
        self.assertEqual(accepted["evaluation"]["execution_version"], 2)
        self.assertFalse(accepted["evaluation"]["stale"])
        card = agent_session_service.list_session_cards()[0]
        self.assertEqual(agent_session_service.acceptance_state(card), "accepted")

        # 同一会话追加要求并再次执行：旧结论过期，快照如实标出。
        self._complete_turn(session["id"], "second result")
        stale = self.runtime.evaluation(session["id"])
        self.assertEqual(stale["status"], "accepted")
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["currentVersion"], 4)
        card = agent_session_service.list_session_cards()[0]
        self.assertEqual(agent_session_service.acceptance_state(card), "stale")
        workspace = self.runtime.overview()["workspace"]
        self.assertEqual(workspace["facts"]["sessions"][0]["acceptance"], "stale")
        self.assertEqual(workspace["artifacts"]["archive"][0]["acceptance"], "stale")

        # 过期结论不能再改，只能针对新产出重新验收。
        refused = self.runtime.submit_evaluation(session["id"], status="rejected")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["reason"], "evaluation_stale")
        fresh = self.runtime.begin_evaluation(session["id"])
        self.assertEqual(fresh["reason"], "evaluation_started")
        self.assertNotEqual(fresh["evaluation"]["id"], accepted["evaluation"]["id"])
        self.assertEqual(fresh["evaluation"]["execution_version"], 4)
        self.assertFalse(fresh["evaluation"]["stale"])
        # 再次 begin 是幂等的（当前产出已在验收中）。
        self.assertEqual(self.runtime.begin_evaluation(session["id"])["reason"], "already_started")

        history = self.runtime.evaluation_history(session["id"])
        self.assertEqual([item["execution_version"] for item in history], [4, 2])
        self.assertEqual([item["stale"] for item in history], [False, True])
        detail = agent_session_service.get_session_detail(session["id"])
        self.assertEqual(detail["evaluation"]["id"], fresh["evaluation"]["id"])
        self.assertEqual(len(detail["evaluationHistory"]), 2)

    def test_running_session_marks_previous_verdict_stale_until_it_completes(self) -> None:
        session = agent_sessions.create_session(
            kind="task", title="Review", agent_target_id="reviewer",
        )
        self._complete_turn(session["id"], "first result")
        self.runtime.begin_evaluation(session["id"])
        self.runtime.submit_evaluation(session["id"], status="rejected", summary="缺测试")
        agent_sessions.set_session_status(session["id"], "running")
        self.assertTrue(self.runtime.evaluation(session["id"])["stale"])
        self.assertEqual(
            agent_session_service.acceptance_state(agent_session_service.list_session_cards()[0]),
            "",
        )
        refused = self.runtime.begin_evaluation(session["id"])
        self.assertEqual(refused["reason"], "execution_not_completed")

    def test_legacy_single_record_schema_is_migrated_and_reads_as_stale(self) -> None:
        session = self.create_completed()
        conn = sqlite3.connect(get_personai_dir() / "agent-sessions.db")
        try:
            conn.executescript(
                """
                CREATE TABLE agent_session_evaluations (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    criteria_json TEXT NOT NULL DEFAULT '[]',
                    results_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT '',
                    evaluator_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX idx_session_evaluations_status
                    ON agent_session_evaluations(status, updated_at);
                """
            )
            conn.execute(
                "INSERT INTO agent_session_evaluations "
                "(id, session_id, status, summary, created_at, updated_at, completed_at) "
                "VALUES ('legacy', ?, 'accepted', '老版本通过', '2026-01-01T00:00:00.000Z', "
                "'2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z')",
                (session["id"],),
            )
            conn.commit()
        finally:
            conn.close()
        # 纯读不迁移，但已能容忍旧列。
        legacy = self.runtime.evaluation(session["id"])
        self.assertEqual(legacy["id"], "legacy")
        self.assertLess(legacy["execution_version"], 0)
        self.assertTrue(legacy["stale"])
        # 写路径迁移表结构，旧记录保留为历史，新记录绑定当前产出。
        started = self.runtime.begin_evaluation(session["id"])
        self.assertEqual(started["reason"], "evaluation_started")
        history = self.runtime.evaluation_history(session["id"])
        self.assertEqual([item["id"] for item in history][-1], "legacy")
        self.assertTrue(history[-1]["stale"])
        self.assertEqual(history[0]["execution_version"], 0)  # 空会话，版本 0 也算当前
        self.assertFalse(history[0]["stale"])

    # ── 返工：带原要求 / 上次结果 / 验收意见生成新委托，旧记录不动 ──

    def test_rework_request_carries_objective_result_and_verdict(self) -> None:
        session = agent_sessions.create_session(
            kind="task", title="整理接入方案", topic="比较三种接入路径",
            agent_target_id="reviewer",
            participants=[{"id": "helper-a", "name": "A"}],
            harness_spec={"objective": "比较三种接入路径并给出推荐"},
        )
        self._complete_turn(session["id"], "推荐服务层接入")
        self.runtime.begin_evaluation(session["id"], criteria=["列出风险", "给出顺序"])
        self.runtime.submit_evaluation(
            session["id"], status="rejected", summary="没有讲清楚回滚",
            results=[
                {"id": "criterion-1", "label": "列出风险", "passed": False, "note": "缺回滚风险"},
                {"id": "criterion-2", "label": "给出顺序", "passed": True},
            ],
        )
        request = self.runtime.rework_request(session["id"], note="重点补回滚方案")
        self.assertTrue(request["ok"], request)
        self.assertEqual(request["title"], "返工：整理接入方案")
        self.assertEqual(request["memberIds"], ["helper-a"])
        self.assertEqual(request["evaluationStatus"], "rejected")
        desc = request["desc"]
        for fragment in (
            "比较三种接入路径并给出推荐", "推荐服务层接入", "结论：未通过",
            "没有讲清楚回滚", "未满足：列出风险（缺回滚风险）", "重点补回滚方案",
        ):
            self.assertIn(fragment, desc)
        self.assertNotIn("给出顺序", desc.split("【验收意见】")[1].split("【补充要求】")[0])
        # 旧记录原样保留。
        self.assertEqual(self.runtime.evaluation(session["id"])["status"], "rejected")
        self.assertEqual(agent_sessions.get_session(session["id"])["title"], "整理接入方案")
        # 返工标题不叠加前缀。
        again = agent_sessions.create_session(
            kind="task", title="返工：整理接入方案", agent_target_id="reviewer",
        )
        agent_sessions.set_session_status(again["id"], "completed")
        self.assertEqual(self.runtime.rework_request(again["id"])["title"], "返工：整理接入方案")

    def test_rework_request_refuses_active_session(self) -> None:
        session = agent_sessions.create_session(kind="task", agent_target_id="reviewer")
        self.assertEqual(self.runtime.rework_request(session["id"])["reason"], "session_active")
        self.assertEqual(self.runtime.rework_request("missing")["reason"], "session_not_found")


class EvaluationBridgeTest(unittest.TestCase):
    """桌宠桥接：验收槽和返工槽把结果和快照一起返回，返工委托进委托箱但不自动开始。"""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))

    def test_bridge_slots_round_trip_and_rework_creates_pending_task(self) -> None:
        import json

        from PySide6.QtCore import QObject

        from personai import members, task_service
        from personai.desktop.task_window import _TaskCanvasBridge
        from personai.desktop.workspace_manager import WorkspaceManager

        member = members.add_member("Builder", "Build the result")
        session = agent_sessions.create_session(
            kind="task", title="Build", topic="build it", agent_target_id="reviewer",
            participants=[{"id": member["id"], "name": "Builder"}],
        )
        agent_sessions.append_message(
            session["id"], role="assistant", kind="assistant", content="built",
        )
        agent_sessions.finish_session(session["id"], "completed")
        manager = WorkspaceManager()
        bridge = _TaskCanvasBridge(manager, QObject())
        self.addCleanup(bridge._cleanup)

        started = json.loads(bridge.beginEvaluation(session["id"], '["可运行"]'))
        self.assertEqual(started["result"]["reason"], "evaluation_started")
        card = started["snapshot"]["agentSessions"]["sessions"][0]
        self.assertEqual(card["evaluation"]["status"], "evaluating")
        self.assertEqual(started["snapshot"]["workspace"]["facts"]["sessions"][0]["acceptance"], "evaluating")

        rejected = json.loads(bridge.submitEvaluation(
            session["id"], "rejected",
            '[{"id":"criterion-1","label":"可运行","passed":false,"note":"报错"}]',
            "启动就报错",
        ))
        self.assertEqual(rejected["result"]["reason"], "evaluation_updated")
        self.assertEqual(rejected["result"]["evaluation"]["status"], "rejected")
        self.assertEqual(rejected["snapshot"]["workspace"]["facts"]["sessions"][0]["acceptance"], "rejected")
        # 执行状态不受验收影响。
        self.assertEqual(rejected["snapshot"]["agentSessions"]["sessions"][0]["status"], "completed")

        preview = json.loads(bridge.reworkRequest(session["id"], ""))
        self.assertTrue(preview["ok"])
        self.assertEqual(task_service.list_tasks(), [])  # 预览不建委托

        created = json.loads(bridge.createReworkTask(session["id"], "先修启动报错"))
        self.assertEqual(created["result"]["reason"], "rework_task_created")
        tasks = created["snapshot"]["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], created["result"]["taskId"])
        self.assertEqual(tasks[0]["title"], "返工：Build")
        self.assertEqual(tasks[0]["status"], "pending")  # 由用户点开始，不自动跑
        self.assertFalse(tasks[0]["running"])
        self.assertEqual(tasks[0]["assistantId"], "pet")
        self.assertEqual(tasks[0]["linkedMembers"], [])
        for fragment in ("build it", "built", "结论：未通过", "启动就报错", "未满足：可运行（报错）", "先修启动报错"):
            self.assertIn(fragment, tasks[0]["desc"])
        # 原会话与验收记录原样保留。
        self.assertEqual(agent_evaluation.get(session["id"])["status"], "rejected")
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "completed")


if __name__ == "__main__":
    unittest.main()
