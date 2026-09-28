"""测试 task_execution 基本流程（不涉及真实模型调用）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from personai.agent import execution as task_execution


class TaskExecutionBasicTests(unittest.TestCase):
    def test_sequential_execution_structure(self) -> None:
        """验证任务按顺序执行，每个帮手完整处理后再进入下一个。"""
        events = task_execution.DiscussionEvents()
        events.on_speaker_start = MagicMock()
        events.on_speaker_done = MagicMock()
        events.on_summary = MagicMock()
        events.on_finished = MagicMock()

        participants = [
            {"id": "a", "name": "帮手A"},
            {"id": "b", "name": "帮手B"},
        ]

        # Mock run_member_agent 返回 AgentTurnOutcome
        from personai.agent.collaboration import AgentTurnOutcome

        def fake_run(member, **kwargs):
            member_name = member.get("name", "")
            return AgentTurnOutcome(
                status="completed",
                text=f"{member_name}的完整任务输出",
                error=None,
            )

        with patch.object(task_execution, "run_member_agent", side_effect=fake_run), \
             patch("personai.provider_client.resolve_model_config", return_value={"provider": "test"}), \
             patch.object(task_execution, "complete_chat", return_value="最终汇总"):

            ctx = task_execution.run_task_execution(
                topic="测试问题",
                participants=participants,
                events=events,
            )

            # 等待后台线程完成
            import time
            for _ in range(30):
                if events.on_finished.called:
                    break
                time.sleep(0.1)

        # 验证执行顺序
        self.assertEqual(events.on_speaker_start.call_count, 2)
        self.assertEqual(events.on_speaker_done.call_count, 2)

        # 第一个是帮手A
        first_call = events.on_speaker_start.call_args_list[0]
        self.assertEqual(first_call[0][0], "a")

        # 第二个是帮手B
        second_call = events.on_speaker_start.call_args_list[1]
        self.assertEqual(second_call[0][0], "b")

        # 生成了汇总
        self.assertTrue(events.on_summary.called)
        self.assertTrue(events.on_finished.called)

    def test_cancel_stops_execution(self) -> None:
        """验证 cancel 能中止任务执行。"""
        events = task_execution.DiscussionEvents()
        events.on_finished = MagicMock()

        participants = [{"id": "a", "name": "帮手A"}]

        from personai.agent.collaboration import AgentTurnOutcome

        with patch.object(task_execution, "run_member_agent", side_effect=lambda *a, **k: AgentTurnOutcome("completed", "output", None)), \
             patch("personai.provider_client.resolve_model_config", return_value={"provider": "test"}):

            ctx = task_execution.run_task_execution(
                topic="测试问题",
                participants=participants,
                events=events,
            )

            # 立即取消
            task_execution.cancel(ctx)

            # 等待线程结束
            import time
            for _ in range(30):
                if events.on_finished.called:
                    break
                time.sleep(0.1)

        self.assertTrue(events.on_finished.called)


if __name__ == "__main__":
    unittest.main()
