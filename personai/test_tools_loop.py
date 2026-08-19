from __future__ import annotations

import unittest

from personai.tools.loop import run_tool_loop
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolResult, ToolSpec


class ToolsLoopTest(unittest.TestCase):
    def test_tool_call_then_final_answer(self) -> None:
        reg = ToolRegistry()
        calls_log: list[str] = []

        def handler(args):
            calls_log.append(args.get("q", ""))
            return ToolResult(ok=True, content="screen=coding")

        reg.register(
            ToolSpec(
                name="get_screen_summary",
                description="x",
                parameters={"type": "object", "properties": {}},
                handler=handler,
            )
        )

        state = {"n": 0}

        def complete_fn(messages, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                return ChatCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="get_screen_summary",
                            arguments={"q": "now"},
                            arguments_raw='{"q":"now"}',
                        )
                    ],
                    finish_reason="tool_calls",
                    raw_message={
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "get_screen_summary",
                                    "arguments": '{"q":"now"}',
                                },
                            }
                        ],
                    },
                )
            return ChatCompletionResult(
                content="你在写代码",
                tool_calls=[],
                finish_reason="stop",
            )

        deltas: list[str] = []
        events: list[dict] = []
        text = run_tool_loop(
            [{"role": "user", "content": "我在干什么"}],
            registry=reg,
            complete_fn=complete_fn,
            max_rounds=4,
            on_delta=deltas.append,
            on_tool_event=events.append,
        )
        self.assertEqual(text, "你在写代码")
        self.assertEqual(calls_log, ["now"])
        self.assertTrue(any(e.get("status") == "running" for e in events))
        self.assertTrue(any(e.get("status") == "done" for e in events))
        self.assertIn("你在写代码", "".join(deltas))

    def test_no_tools_plain_answer(self) -> None:
        reg = ToolRegistry()

        def complete_fn(messages, **kwargs):
            return ChatCompletionResult(content="plain", tool_calls=[])

        text = run_tool_loop(
            [{"role": "user", "content": "hi"}],
            registry=reg,
            complete_fn=complete_fn,
            max_rounds=3,
        )
        self.assertEqual(text, "plain")

    def test_unknown_tool_returns_error_message_to_model(self) -> None:
        reg = ToolRegistry()
        state = {"n": 0}
        seen_tool_msgs: list[dict] = []

        def complete_fn(messages, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                return ChatCompletionResult(
                    content="",
                    tool_calls=[ToolCall(id="x", name="nope", arguments={})],
                )
            # capture tool message from previous round
            for m in messages:
                if m.get("role") == "tool":
                    seen_tool_msgs.append(m)
            return ChatCompletionResult(content="done")

        text = run_tool_loop(
            [{"role": "user", "content": "x"}],
            registry=reg,
            complete_fn=complete_fn,
            max_rounds=3,
        )
        self.assertEqual(text, "done")
        self.assertTrue(seen_tool_msgs)
        self.assertIn("unknown tool", seen_tool_msgs[0]["content"])

    def test_confirmation_approval_executes_tool(self) -> None:
        reg = ToolRegistry()
        executed = []
        reg.register(
            ToolSpec(
                name="write_change",
                description="changes files",
                parameters={"type": "object", "properties": {}},
                handler=lambda _args: executed.append(True)
                or ToolResult(ok=True, content="changed"),
                requires_confirmation=True,
                risk="high",
            )
        )
        calls = {"count": 0}
        events = []

        def complete(messages, **_kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return ChatCompletionResult(
                    tool_calls=[ToolCall(id="c1", name="write_change", arguments={})]
                )
            return ChatCompletionResult(content="done")

        result = run_tool_loop(
            [{"role": "user", "content": "change it"}],
            registry=reg,
            complete_fn=complete,
            on_tool_event=events.append,
            request_approval=lambda interaction: {"decision": "approve"},
        )

        self.assertEqual(result, "done")
        self.assertEqual(executed, [True])
        self.assertTrue(any(item.get("status") == "approved" for item in events))

    def test_confirmation_reject_and_revise_do_not_execute_tool(self) -> None:
        for decision in ("reject", "revise"):
            with self.subTest(decision=decision):
                reg = ToolRegistry()
                executed = []
                reg.register(
                    ToolSpec(
                        name="write_change",
                        description="changes files",
                        parameters={"type": "object", "properties": {}},
                        handler=lambda _args: executed.append(True),
                        requires_confirmation=True,
                    )
                )
                calls = {"count": 0}
                tool_messages = []

                def complete(messages, **_kwargs):
                    calls["count"] += 1
                    if calls["count"] == 1:
                        return ChatCompletionResult(
                            tool_calls=[
                                ToolCall(id="c1", name="write_change", arguments={})
                            ]
                        )
                    tool_messages.extend(
                        message for message in messages if message.get("role") == "tool"
                    )
                    return ChatCompletionResult(content="adjusted")

                result = run_tool_loop(
                    [{"role": "user", "content": "change it"}],
                    registry=reg,
                    complete_fn=complete,
                    request_approval=lambda _interaction: {
                        "decision": decision,
                        "content": "use another path",
                    },
                )

                self.assertEqual(result, "adjusted")
                self.assertEqual(executed, [])
                self.assertIn("use another path", tool_messages[0]["content"])


if __name__ == "__main__":
    unittest.main()


class BuildToolsHintTest(unittest.TestCase):
    """工具提示按注册表动态生成:联网开着必须显式授权主动搜索。"""

    @staticmethod
    def _registry(*names: str):
        class _Spec:
            def __init__(self, name: str) -> None:
                self.name = name

        class _Reg:
            def list_specs(self):
                return [_Spec(n) for n in names]

        return _Reg()

    def test_mentions_web_when_registered(self) -> None:
        from personai.tools.loop import build_tools_hint

        hint = build_tools_hint(self._registry("web_search", "web_fetch"))
        self.assertIn("你能联网", hint)
        self.assertIn("主动去查", hint)
        self.assertIn("不要等用户说", hint)

    def test_no_web_claim_when_web_disabled(self) -> None:
        # 联网关着时不许暗示模型能上网,否则它会调不存在的工具
        from personai.tools.loop import build_tools_hint

        hint = build_tools_hint(self._registry("read_file", "list_files"))
        self.assertNotIn("你能联网", hint)
        self.assertIn("只读工具", hint)

    def test_mentions_system_status_when_registered(self) -> None:
        from personai.tools.loop import build_tools_hint

        hint = build_tools_hint(self._registry("get_system_status"))
        self.assertIn("get_system_status", hint)

    def test_broken_registry_degrades_to_base_hint(self) -> None:
        from personai.tools.loop import build_tools_hint

        class _Broken:
            def list_specs(self):
                raise RuntimeError("boom")

        hint = build_tools_hint(_Broken())
        self.assertIn("只读工具", hint)

    def test_mentions_memory_when_registered(self) -> None:
        from personai.tools.loop import build_tools_hint

        hint = build_tools_hint(self._registry("save_memory", "recall_memory"))
        self.assertIn("save_memory", hint)
        self.assertIn("recall_memory", hint)
        self.assertIn("不需要用户再重复", hint)


class MessagesWithHintTest(unittest.TestCase):
    @staticmethod
    def _registry():
        class _Spec:
            name = "web_search"

        class _Reg:
            def list_specs(self):
                return [_Spec()]

        return _Reg()

    def test_appends_to_existing_system_without_mutating(self) -> None:
        from personai.tools.loop import messages_with_tools_hint

        original = [
            {"role": "system", "content": "人设"},
            {"role": "user", "content": "你好"},
        ]
        out = messages_with_tools_hint(original, self._registry())
        self.assertIn("人设", out[0]["content"])
        self.assertIn("你能联网", out[0]["content"])
        self.assertEqual(original[0]["content"], "人设", "不许就地修改原消息")

    def test_inserts_system_when_absent(self) -> None:
        from personai.tools.loop import messages_with_tools_hint

        out = messages_with_tools_hint([{"role": "user", "content": "hi"}], self._registry())
        self.assertEqual(out[0]["role"], "system")
        self.assertIn("你能联网", out[0]["content"])
        self.assertEqual(out[1]["role"], "user")


class RunLoopWithFallbackTest(unittest.TestCase):
    @staticmethod
    def _registry():
        class _Reg:
            def list_specs(self):
                return []

        return _Reg()

    def test_loop_success_skips_fallback(self) -> None:
        from unittest.mock import patch

        from personai.tools import loop as loop_mod

        plain_calls: list = []
        with patch.object(loop_mod, "run_tool_loop", return_value="答案"):
            result = loop_mod.run_tool_loop_with_fallback(
                [{"role": "user", "content": "q"}],
                registry=self._registry(),
                complete_fn=lambda *a, **k: None,
                stream_fn=None,
                plain_stream=lambda msgs: plain_calls.append(msgs) or "兜底",
                max_rounds=3,
            )
        self.assertEqual(result, "答案")
        self.assertEqual(plain_calls, [])

    def test_loop_failure_falls_back_once_with_original_messages(self) -> None:
        from unittest.mock import patch

        from personai.tools import loop as loop_mod

        original = [{"role": "system", "content": "人设"}, {"role": "user", "content": "q"}]
        plain_calls: list = []
        with patch.object(loop_mod, "run_tool_loop", side_effect=RuntimeError("provider down")):
            result = loop_mod.run_tool_loop_with_fallback(
                original,
                registry=self._registry(),
                complete_fn=lambda *a, **k: None,
                stream_fn=None,
                plain_stream=lambda msgs: plain_calls.append(msgs) or "兜底",
                max_rounds=3,
            )
        self.assertEqual(result, "兜底")
        self.assertEqual(len(plain_calls), 1)
        # 兜底必须用原始消息:没有工具时 system 不许残留「你能联网」
        self.assertEqual(plain_calls[0], original)

    def test_stopped_turn_skips_fallback(self) -> None:
        from unittest.mock import patch

        from personai.tools import loop as loop_mod

        plain_calls: list = []
        with patch.object(loop_mod, "run_tool_loop", return_value=""):
            result = loop_mod.run_tool_loop_with_fallback(
                [{"role": "user", "content": "q"}],
                registry=self._registry(),
                complete_fn=lambda *a, **k: None,
                stream_fn=None,
                plain_stream=lambda msgs: plain_calls.append(msgs) or "兜底",
                max_rounds=3,
                should_stop=lambda: True,
            )
        self.assertEqual(result, "")
        self.assertEqual(plain_calls, [], "用户已停止时不许再发兜底请求")

    def test_hint_applied_inside_loop_messages(self) -> None:
        from unittest.mock import patch

        from personai.tools import loop as loop_mod

        class _Spec:
            name = "web_search"

        class _Reg:
            def list_specs(self):
                return [_Spec()]

        seen: list = []

        def fake_loop(messages, **kwargs):
            seen.append(messages)
            return "ok"

        with patch.object(loop_mod, "run_tool_loop", side_effect=fake_loop):
            loop_mod.run_tool_loop_with_fallback(
                [{"role": "system", "content": "人设"}],
                registry=_Reg(),
                complete_fn=lambda *a, **k: None,
                stream_fn=None,
                plain_stream=lambda msgs: "兜底",
                max_rounds=3,
            )
        self.assertIn("你能联网", seen[0][0]["content"])
