from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from personai.agent import auto_evaluation as auto, evaluation as agent_evaluation, sessions as agent_sessions
from personai.agent.harness import HarnessRuntime
from personai.event_bus import get_event_bus
from personai.services import auto_review_service as svc


class ParseReviewTest(unittest.TestCase):
    criteria = [
        {"id": "c1", "label": "有测试", "required": True},
        {"id": "c2", "label": "有截图", "required": False},
    ]

    def test_strict_json_and_code_fence(self) -> None:
        reply = '```json\n{"verdict":"accepted","summary":"都满足","results":[{"id":"c1","passed":true,"note":"ok"},{"id":"c2","passed":true,"note":""}]}\n```'
        parsed = auto.parse_review(reply, criteria=self.criteria)
        self.assertEqual(parsed["status"], "accepted")
        self.assertTrue(parsed["parse_ok"])
        self.assertEqual([r["id"] for r in parsed["results"]], ["c1", "c2"])
        self.assertEqual(parsed["results"][0]["label"], "有测试")

    def test_accepted_with_failed_required_is_downgraded(self) -> None:
        reply = '{"verdict":"accepted","summary":"看起来不错","results":[{"id":"c1","passed":false,"note":"没跑测试"}]}'
        parsed = auto.parse_review(reply, criteria=self.criteria)
        self.assertEqual(parsed["status"], "rejected")
        self.assertIn("必要条件被判为不满足", parsed["summary"])
        # 漏判的条件补成未判定，而不是默默当通过。
        self.assertEqual(parsed["results"][1]["passed"], None)

    def test_accepted_with_unjudged_required_is_blocked(self) -> None:
        reply = '{"verdict":"accepted","summary":"","results":[{"id":"c2","passed":true}]}'
        parsed = auto.parse_review(reply, criteria=self.criteria)
        self.assertEqual(parsed["status"], "blocked")

    def test_optional_failure_keeps_acceptance(self) -> None:
        reply = '{"verdict":"accepted","summary":"核心满足","results":[{"id":"c1","passed":true},{"id":"c2","passed":false,"note":"无截图"}]}'
        self.assertEqual(auto.parse_review(reply, criteria=self.criteria)["status"], "accepted")

    def test_garbage_or_unknown_verdict_is_blocked_never_pass(self) -> None:
        for reply in ("我觉得可以通过", "", '{"verdict":"pass"}', "[1,2]"):
            with self.subTest(reply=reply):
                parsed = auto.parse_review(reply, criteria=[])
                self.assertEqual(parsed["status"], "blocked")
                self.assertTrue(parsed["summary"])

    def test_without_criteria_model_supplies_checkpoints(self) -> None:
        reply = '{"verdict":"rejected","summary":"缺步骤","results":[{"id":"auto-1","label":"给出步骤","passed":false,"note":"只有结论"}]}'
        parsed = auto.parse_review(reply, criteria=[])
        self.assertEqual(parsed["status"], "rejected")
        self.assertEqual(parsed["results"][0]["label"], "给出步骤")


class ReviewSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        get_event_bus().clear_history()
        self.addCleanup(get_event_bus().clear_history)
        svc.reset_for_tests()
        self.runtime = HarnessRuntime()

    def _completed(self, content: str = "推荐服务层接入，附三步实施顺序。", **kwargs) -> dict:
        session = agent_sessions.create_session(
            kind="task", title="整理方案", topic="比较接入路径",
            agent_target_id="reviewer", harness_spec={"objective": "比较三种接入路径并给出推荐"},
            **kwargs,
        )
        turn = agent_sessions.start_turn(session["id"], "reviewer")
        agent_sessions.append_message(
            session["id"], role="user", kind="prompt", content="比较三种接入路径并给出推荐",
            turn_id=turn["id"],
        )
        if content:
            agent_sessions.append_message(
                session["id"], role="assistant", kind="assistant", content=content,
                agent_id="reviewer", turn_id=turn["id"],
            )
        agent_sessions.finish_turn(turn["id"])
        agent_sessions.finish_session(session["id"], "completed")
        return session

    def test_review_writes_verdict_bound_to_current_output(self) -> None:
        session = self._completed()
        seen: list[list[dict]] = []

        def fake(messages: list[dict]) -> str:
            seen.append(messages)
            return json.dumps({
                "verdict": "rejected", "summary": "没有给出风险。",
                "results": [{"id": "auto-1", "label": "列出风险", "passed": False, "note": "缺"}],
            })

        result = auto.review_session(session["id"], complete=fake)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason"], "auto_reviewed")
        evaluation = result["evaluation"]
        self.assertEqual(evaluation["status"], "rejected")
        self.assertEqual(evaluation["evaluator_id"], auto.AUTO_EVALUATOR_ID)
        self.assertEqual(evaluation["execution_version"], 2)
        self.assertFalse(evaluation["stale"])
        # 提示词里带上了委托要求和交付结果，且交付文本被当成数据。
        user_prompt = seen[0][1]["content"]
        self.assertIn("比较三种接入路径并给出推荐", user_prompt)
        self.assertIn("推荐服务层接入", user_prompt)
        self.assertIn("自行提炼", user_prompt)
        # 执行状态不受影响；返工请求能带上自动验收意见。
        self.assertEqual(agent_sessions.get_session(session["id"])["status"], "completed")
        rework = self.runtime.rework_request(session["id"])
        self.assertIn("未满足：列出风险（缺）", rework["desc"])

    def test_review_respects_user_criteria_and_existing_evaluating_record(self) -> None:
        session = self._completed()
        self.runtime.begin_evaluation(session["id"], criteria=["有实施顺序", "列出风险"])
        result = auto.review_session(
            session["id"],
            complete=lambda messages: json.dumps({
                "verdict": "accepted", "summary": "都有。",
                "results": [
                    {"id": "criterion-1", "passed": True, "note": ""},
                    {"id": "criterion-2", "passed": True, "note": ""},
                ],
            }),
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["evaluation"]["status"], "accepted")
        self.assertEqual(
            [r["label"] for r in result["evaluation"]["results"]], ["有实施顺序", "列出风险"],
        )
        # 记录只有一条：接着用户开的那条，不是另起一条。
        self.assertEqual(len(self.runtime.evaluation_history(session["id"])), 1)

    def test_review_never_overrides_user_verdict_on_same_output(self) -> None:
        session = self._completed()
        self.runtime.begin_evaluation(session["id"])
        self.runtime.submit_evaluation(session["id"], status="accepted", summary="我看过了")
        result = auto.review_session(session["id"], complete=lambda m: '{"verdict":"rejected"}')
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "already_judged_by_user")
        self.assertEqual(self.runtime.evaluation(session["id"])["summary"], "我看过了")
        # 用户可以随时改判自动验收的结论，反过来不行。
        forced = auto.review_session(session["id"], complete=lambda m: '{"verdict":"rejected","summary":"x","results":[]}', force=True)
        self.assertTrue(forced["ok"])
        began = self.runtime.begin_evaluation(session["id"])
        self.assertEqual(began["reason"], "already_started")
        self.assertTrue(self.runtime.submit_evaluation(session["id"], status="accepted", summary="改判")["ok"])

    def test_model_failure_and_empty_deliverable_become_blocked(self) -> None:
        session = self._completed()

        def boom(messages: list[dict]) -> str:
            raise RuntimeError("provider down")

        result = auto.review_session(session["id"], complete=boom)
        self.assertTrue(result["ok"])
        self.assertEqual(result["evaluation"]["status"], "blocked")
        self.assertIn("provider down", result["evaluation"]["summary"])
        self.assertFalse(result["parseOk"])

        empty = self._completed(content="")
        calls: list[int] = []
        result = auto.review_session(empty["id"], complete=lambda m: calls.append(1) or "{}")
        self.assertEqual(result["evaluation"]["status"], "blocked")
        self.assertEqual(calls, [])  # 没有交付文本就不花模型调用

    def test_review_refuses_unfinished_or_child_sessions(self) -> None:
        running = agent_sessions.create_session(kind="task", agent_target_id="reviewer")
        self.assertEqual(auto.review_session(running["id"])["reason"], "execution_not_completed")
        parent = self._completed()
        child = agent_sessions.create_session(
            kind="agent", agent_target_id="reviewer", parent_session_id=parent["id"],
        )
        agent_sessions.finish_session(child["id"], "completed")
        self.assertEqual(auto.review_session(child["id"])["reason"], "not_root_session")
        self.assertEqual(auto.review_session("missing")["reason"], "session_not_found")

    def test_stale_output_during_review_is_not_recorded(self) -> None:
        session = self._completed()

        def rerun_then_reply(messages: list[dict]) -> str:
            # 模型思考期间用户又追加了一轮：旧记录过期，结论不能写到新产出上。
            turn = agent_sessions.start_turn(session["id"], "reviewer", client_submit_id="again")
            agent_sessions.append_message(
                session["id"], role="assistant", kind="assistant", content="第二版",
                agent_id="reviewer", turn_id=turn["id"],
            )
            agent_sessions.finish_turn(turn["id"])
            agent_sessions.finish_session(session["id"], "completed")
            return '{"verdict":"accepted","summary":"ok","results":[]}'

        result = auto.review_session(session["id"], complete=rerun_then_reply)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "evaluation_stale")
        self.assertEqual(self.runtime.evaluation(session["id"])["status"], "evaluating")
        self.assertTrue(self.runtime.evaluation(session["id"])["stale"])


class AutoReviewServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        get_event_bus().clear_history()
        self.addCleanup(get_event_bus().clear_history)
        svc.reset_for_tests()
        self.addCleanup(svc.reset_for_tests)

    def _completed(self) -> dict:
        session = agent_sessions.create_session(kind="task", title="T", agent_target_id="r")
        agent_sessions.append_message(session["id"], role="assistant", kind="assistant", content="结果足够长的一段交付文本")
        return session

    def test_service_reviews_completed_root_sessions_only_when_enabled(self) -> None:
        requested: list[str] = []
        service = svc.AutoReviewService()
        with patch.object(svc, "request_review", side_effect=lambda sid, **kw: requested.append(sid)):
            with patch.object(auto, "load_app_config", return_value={"autoReview": {"enabled": False}}):
                service.start()
                self.addCleanup(service.stop)
                session = self._completed()
                agent_sessions.finish_session(session["id"], "completed")
                self.assertEqual(requested, [])
            with patch.object(auto, "load_app_config", return_value={"autoReview": {"enabled": True}}):
                agent_sessions.finish_session(session["id"], "completed")
                self.assertEqual(requested, [session["id"]])
                failed = agent_sessions.create_session(kind="task", agent_target_id="r")
                agent_sessions.finish_session(failed["id"], "failed")
                self.assertEqual(requested, [session["id"]])  # 失败不验收
            service.stop()
            agent_sessions.finish_session(session["id"], "completed")
            self.assertEqual(requested, [session["id"]])  # 停掉后不再触发

    def test_request_review_dedupes_in_flight_and_notifies(self) -> None:
        session = self._completed()
        agent_sessions.finish_session(session["id"], "completed")
        notices: list[tuple[str, str]] = []
        with patch.object(svc.notification_service, "notify", side_effect=lambda t, b="", **k: notices.append((t, b))):
            result = svc.request_review(
                session["id"], wait=True,
                complete=lambda m: '{"verdict":"accepted","summary":"可以交付。","results":[]}',
            )
        self.assertEqual(result["reason"], "auto_reviewed")
        self.assertEqual(notices, [("自动验收：通过", "可以交付。")])
        self.assertFalse(svc.in_flight(session["id"]))
        self.assertEqual(svc.request_review("missing", wait=True)["reason"], "session_not_found")

    def test_bridge_slot_starts_background_review_and_returns_snapshot(self) -> None:
        from PySide6.QtCore import QObject

        from personai.desktop.task_window import _TaskCanvasBridge
        from personai.desktop.workspace_manager import WorkspaceManager

        session = self._completed()
        agent_sessions.finish_session(session["id"], "completed")
        bridge = _TaskCanvasBridge(WorkspaceManager(), QObject())
        self.addCleanup(bridge._cleanup)
        with patch.object(
            svc, "request_review",
            return_value={"ok": True, "reason": "review_started", "sessionId": session["id"]},
        ) as request:
            response = json.loads(bridge.autoReview(session["id"]))
        request.assert_called_once_with(session["id"], source="desktop")
        self.assertEqual(response["result"]["reason"], "review_started")
        self.assertEqual(response["snapshot"]["agentSessions"]["sessions"][0]["id"], session["id"])


if __name__ == "__main__":
    unittest.main()
