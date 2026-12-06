"""沙箱拒绝要给可执行的下一步；轮数用尽也要先汇总。

两条都是「模型看得到、用户感觉得到」的文案层修复，所以测的是最终落到
模型上下文里的文本，而不是内部变量。

背景：
- 以前 list_files 越界只回 `PathSandboxError: path escapes workspace root`。
  模型把它当成「读不了」，直接向用户复述 —— 用户看到的是「不能读文件吗」，
  现在必须按真实拒绝返回的升格指引重试；没有指引时在目标目录新建会话。
- 以前 max_rounds=4，「列目录 + 读几个文件」走不完，收尾提示是
  「已达到本次工具请求轮数上限」，模型就只道歉不汇总，用户看到的是一大堆
  工具调用卡片加一句「还没读完」。
"""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, path_read, study_read, document_write

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.tools.loop import _FINAL_ANSWER_RULES  # noqa: E402
from personai.tools.policy import (  # noqa: E402
    PathSandboxError,
    ToolsConfig,
    sandbox_error_text,
)
from personai.tools.registry import ToolRegistry  # noqa: E402
from personai.tools.types import ToolCall, ToolSpec  # noqa: E402


class SandboxErrorTextTest(unittest.TestCase):
    """三类拒绝的下一步完全不同，不能一律加长同一段话。"""

    def test_scope_escape_points_at_exact_escalation_or_new_session(self) -> None:
        text = sandbox_error_text(PathSandboxError("path escapes workspace root"))
        self.assertIn("path escapes workspace root", text)
        self.assertNotIn("sandbox_permissions", text)
        self.assertIn("直接发起审批", text)
        self.assertNotIn("request_workspace_access", text)
        self.assertIn("不是文件不存在", text)
        self.assertIn("不会成功", text, "要明确劝阻换写法重试")
        self.assertIn("新会话", text)
        self.assertIn("工作区固定", text)

    def test_outside_allowed_paths_gets_the_same_route(self) -> None:
        text = sandbox_error_text(PathSandboxError("path is outside allowedPaths: docs/x.md"))
        self.assertNotIn("sandbox_permissions", text)
        self.assertIn("直接发起审批", text)
        self.assertNotIn("request_workspace_access", text)

    def test_denied_is_not_an_authorization_problem(self) -> None:
        """凭据目录申请也不会过 —— 让模型去申请只会浪费一轮。"""
        text = sandbox_error_text(PathSandboxError("path is denied: .ssh/id_rsa"))
        self.assertIn("不会通过", text)
        self.assertNotIn("request_workspace_access", text)
        self.assertIn("不要重试", text)

    def test_missing_file_is_an_input_problem(self) -> None:
        text = sandbox_error_text(PathSandboxError("path does not exist: src/main.py"))
        self.assertIn("list_files", text)
        self.assertNotIn("request_workspace_access", text)

    def test_unknown_reason_passes_through(self) -> None:
        self.assertEqual(sandbox_error_text(PathSandboxError("path is empty")), "path is empty")


class ListFilesErrorIsActionableTest(unittest.TestCase):
    """走真实 list_files 处理器，防止「只在 registry 兜底」这种假修复。"""

    def test_out_of_workspace_listing_tells_the_model_what_to_do(self) -> None:
        from personai.tools import builtin

        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            cfg = ToolsConfig(workspace_root=outside / "inner", allowed_paths=[])
            (outside / "inner").mkdir()
            result = builtin.tool_list_files({"path": str(outside)}, config=cfg)

        self.assertFalse(result.ok)
        self.assertNotIn("sandbox_permissions", result.error)
        self.assertIn("直接发起审批", result.error)
        self.assertIn("新会话", result.error)
        self.assertNotIn("request_workspace_access", result.error)
        self.assertNotIn("PathSandboxError:", result.error, "别把异常类名丢给模型")

    def test_read_file_out_of_workspace_is_also_actionable(self) -> None:
        from personai.tools import builtin

        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            cfg = ToolsConfig(workspace_root=outside / "inner", allowed_paths=[])
            (outside / "inner").mkdir()
            (outside / "secret.txt").write_text("x", encoding="utf-8")
            result = builtin.tool_read_file({"path": str(outside / "secret.txt")}, config=cfg)

        self.assertFalse(result.ok)
        self.assertNotIn("sandbox_permissions", result.error)
        self.assertIn("直接发起审批", result.error)
        self.assertIn("新会话", result.error)
        self.assertNotIn("request_workspace_access", result.error)

    def test_other_failures_keep_their_exception_type(self) -> None:
        registry = ToolRegistry()
        registry.register(
            ToolSpec(capabilities=ToolCapabilities(),
                name="boom", description="d",
                parameters={"type": "object", "properties": {}},
                handler=lambda _a: (_ for _ in ()).throw(RuntimeError("kaboom")),
            )
        )
        result = registry.execute(ToolCall(id="c2", name="boom", arguments={}))
        self.assertIn("RuntimeError: kaboom", result.error)


class FinalAnswerSummaryRulesTest(unittest.TestCase):
    """收尾提示必须要求先汇总，而不是把轮数用尽当答复。"""

    def test_rules_require_a_summary_first(self) -> None:
        self.assertIn("汇总", _FINAL_ANSWER_RULES)

    def test_rules_forbid_listing_tool_calls_as_the_answer(self) -> None:
        self.assertIn("不要只罗列", _FINAL_ANSWER_RULES)

    def test_rules_forbid_passing_the_round_limit_off_as_an_answer(self) -> None:
        self.assertIn("轮数用尽", _FINAL_ANSWER_RULES)

    def test_existing_honesty_rules_survive(self) -> None:
        # 原有约束不能被新文案挤掉：不得编造交付、要区分已核实与未完成。
        self.assertIn("不得声称", _FINAL_ANSWER_RULES)
        self.assertIn("不要继续请求工具", _FINAL_ANSWER_RULES)


class MaxRoundsBudgetTest(unittest.TestCase):
    """4 步走不完「列目录 → 读几个文件 → 汇总」。"""

    def test_default_budget_fits_a_small_project_read(self) -> None:
        self.assertGreaterEqual(ToolsConfig().max_rounds, 8)

    def test_budget_is_configurable(self) -> None:
        with patch("personai.tools.policy.load_app_config",
                   lambda: {"tools": {"maxRounds": 3}}):
            from personai.tools.policy import load_tools_config

            self.assertEqual(load_tools_config().max_rounds, 3)

    def test_budget_is_clamped(self) -> None:
        with patch("personai.tools.policy.load_app_config",
                   lambda: {"tools": {"maxRounds": 999}}):
            from personai.tools.policy import load_tools_config

            self.assertEqual(load_tools_config().max_rounds, 12)

    def test_workbench_has_no_round_cap_while_unattended_and_pet_remain_bounded(self) -> None:
        from personai.tools.capabilities import ToolCapabilities
        from personai.tools.loop import run_tool_loop
        from personai.tools.policy import load_tools_config
        from personai.tools.registry import ToolRegistry
        from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec

        self.assertIsNone(load_tools_config({}, workbench=True).max_rounds)
        self.assertEqual(load_tools_config({}, unattended_task=True).max_rounds, 24)
        self.assertEqual(load_tools_config({"tools": {"maxRounds": 999}}, unattended_task=True).max_rounds, 32)
        self.assertEqual(load_tools_config({}).max_rounds, 8)

        steps: list[int] = []
        reg = ToolRegistry()
        reg.register(ToolSpec(name="step_tool", description="step", parameters={},
                              capabilities=ToolCapabilities(),
                              handler=lambda _args: steps.append(len(steps) + 1) or f"ok-{len(steps)}"))

        def complete(messages, **_kwargs):
            if len(steps) >= 16:
                return ChatCompletionResult(content="done after 16 unbounded steps")
            return ChatCompletionResult(tool_calls=[ToolCall(f"c-{len(steps)}", "step_tool", {})])

        reply = run_tool_loop([{"role": "user", "content": "work"}], registry=reg,
                              complete_fn=complete, max_rounds=None, pause_on_budget=True)
        self.assertEqual(reply, "done after 16 unbounded steps")
        self.assertEqual(len(steps), 16)


if __name__ == "__main__":
    unittest.main()
