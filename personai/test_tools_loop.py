from __future__ import annotations

import unittest

from personai.tools.loop import (
    ToolLoopError, ToolReplyError, run_tool_loop, run_tool_loop_with_fallback,
    messages_with_tools_hint, without_tool_loop_prompts,
)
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

    def test_loop_failure_falls_back_once_with_original_context_and_final_rules(self) -> None:
        from unittest.mock import patch

        from personai.tools import loop as loop_mod

        original = [{"role": "system", "content": "人设"}, {"role": "user", "content": "q"}]
        plain_calls: list = []
        with patch.object(loop_mod, "run_tool_loop", side_effect=ToolLoopError("provider down", original)):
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
        self.assertEqual(plain_calls[0][:-1], original)
        self.assertIn("本次请求不提供工具", plain_calls[0][-1]["content"])
        self.assertNotIn("你能联网", str(plain_calls[0]))
        self.assertEqual(len(original), 2)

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


class StripFakeToolCallsTest(unittest.TestCase):
    """模型用正文假装调工具时的剥离:真调用走 tool_calls 字段,正文里的是噪声。"""

    _DSML = (
        '<｜｜DSML｜｜tool_calls>\n'
        '<｜｜DSML｜｜invoke name="web_fetch">\n'
        '<｜｜DSML｜｜parameter name="url" string="true">https://e.test/a</｜｜DSML｜｜parameter>\n'
        '</｜｜DSML｜｜invoke>\n'
        '</｜｜DSML｜｜tool_calls>'
    )

    def test_keeps_prose_and_drops_block(self) -> None:
        from personai.tools.loop import strip_fake_tool_calls

        text, stripped = strip_fake_tool_calls("我来查一下。\n" + self._DSML)
        self.assertTrue(stripped)
        self.assertEqual(text, "我来查一下。")

    def test_pure_block_becomes_empty(self) -> None:
        from personai.tools.loop import strip_fake_tool_calls

        text, stripped = strip_fake_tool_calls(self._DSML)
        self.assertTrue(stripped)
        self.assertEqual(text, "")

    def test_unclosed_block_is_still_stripped(self) -> None:
        # 流式被截断时只剩开头标记,同样不能露给用户
        from personai.tools.loop import strip_fake_tool_calls

        text, stripped = strip_fake_tool_calls('好的\n<｜｜DSML｜｜tool_calls>\n<invoke name="x">')
        self.assertTrue(stripped)
        self.assertEqual(text, "好的")

    def test_other_dialects(self) -> None:
        from personai.tools.loop import strip_fake_tool_calls

        for raw in (
            "查询中<function_calls><invoke name='a'></invoke></function_calls>",
            "查询中<tool_call>{\"name\":\"a\"}</tool_call>",
        ):
            text, stripped = strip_fake_tool_calls(raw)
            self.assertTrue(stripped, raw)
            self.assertEqual(text, "查询中")

    def test_plain_text_untouched(self) -> None:
        # 行内提到工具名/普通尖括号不该被误删
        from personai.tools.loop import strip_fake_tool_calls

        for raw in (
            "帮我看看 tool_call 这个字段是什么",
            "用 <div> 包一层",
            "web_fetch 工具怎么用？",
            "",
        ):
            text, stripped = strip_fake_tool_calls(raw)
            self.assertFalse(stripped, raw)
            self.assertEqual(text, raw)


class ToolTimeoutFallbackTest(unittest.TestCase):
    """工具那一跳失败后的行为:不许原地无工具重试(会诱导模型编造调用)。"""

    @staticmethod
    def _registry() -> ToolRegistry:
        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="web_fetch",
                description="fetch",
                parameters={"type": "object", "properties": {}},
                handler=lambda args: ToolResult(ok=True, content="x"),
            )
        )
        return reg

    def test_tool_hop_failure_propagates(self) -> None:
        # 超时/4xx 必须抛给外层,由它用不带工具引导的原始消息兜底
        calls: list[dict] = []

        def complete_fn(messages, **kwargs):
            calls.append(kwargs)
            raise RuntimeError("The read operation timed out")

        with self.assertRaises(RuntimeError):
            run_tool_loop(
                [{"role": "user", "content": "查一下"}],
                registry=self._registry(),
                complete_fn=complete_fn,
                max_rounds=3,
            )
        self.assertEqual(len(calls), 1, "只应发一次带工具的请求,不许原地重试")
        self.assertIn("tools", calls[0])

    def test_fake_tool_call_only_content_raises(self) -> None:
        # 正文整条都是伪调用 → 抛给外层重来,不能把标记当回答
        def complete_fn(messages, **kwargs):
            return ChatCompletionResult(
                content=StripFakeToolCallsTest._DSML, finish_reason="stop"
            )

        with self.assertRaises(RuntimeError):
            run_tool_loop(
                [{"role": "user", "content": "查一下"}],
                registry=self._registry(),
                complete_fn=complete_fn,
                max_rounds=2,
            )

    def test_fake_tool_call_with_prose_is_not_a_completed_answer(self) -> None:
        deltas: list[str] = []

        def complete_fn(messages, **kwargs):
            return ChatCompletionResult(
                content="我查到了 A。\n" + StripFakeToolCallsTest._DSML,
                finish_reason="stop",
            )

        with self.assertRaises(ToolLoopError):
            run_tool_loop(
                [{"role": "user", "content": "查一下"}],
                registry=self._registry(), complete_fn=complete_fn,
                max_rounds=2, on_delta=deltas.append,
            )
        self.assertEqual(deltas, [])


class ToolFinalizationTest(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.executed, self.requests, self.deltas = [], [], []
        self.registry.register(ToolSpec(
            name="web_search", description="search", parameters={},
            handler=lambda args: self.executed.append(args) or ToolResult(
                ok=True, content="四川 2024 参考资料 https://example.test/sc"),
        ))

    def tool_reply(self, messages, **kwargs):
        self.requests.append((list(messages), kwargs))
        return ChatCompletionResult(tool_calls=[ToolCall(
            "call-" + str(len(self.requests)), "web_search", {"query": "四川专升本"},
        )])

    def test_every_budgeted_round_executes_then_summarizes_once(self):
        for budget in (1, 4):
            with self.subTest(budget=budget):
                self.executed.clear()
                self.requests.clear()
                finals = []

                def stream(messages, **kwargs):
                    self.assertEqual(self.deltas, [])
                    finals.append(messages)
                    self.assertNotIn("tools", kwargs)
                    kwargs["on_delta"]("已找到参考资料；")
                    self.assertEqual(self.deltas, [])
                    kwargs["on_delta"]("2027 年大纲仍待核实。")
                    return "已找到参考资料；2027 年大纲仍待核实。"

                original = [{"role": "system", "content": "Pet persona"},
                            {"role": "user", "content": "2027 年四川专升本"}]
                result = run_tool_loop_with_fallback(
                    original, registry=self.registry, complete_fn=self.tool_reply,
                    stream_fn=stream, plain_stream=lambda _: self.fail("extra request"),
                    max_rounds=budget, on_delta=self.deltas.append,
                )
                self.assertEqual(len(self.executed), budget)
                self.assertEqual(len(self.requests), budget)
                self.assertEqual(len(finals), 1)
                self.assertEqual(len([m for m in finals[0] if m["role"] == "tool"]), budget)
                self.assertNotIn("你能联网", str(finals[0]))
                self.assertIn("不得声称", finals[0][-1]["content"])
                self.assertEqual(self.deltas, [result])
                self.assertEqual(original[0]["content"], "Pet persona")
                clean = without_tool_loop_prompts(finals[0], self.registry)
                self.assertNotIn("本轮工具收尾", str(clean))
                next_turn = messages_with_tools_hint(clean, self.registry)
                self.assertEqual(str(next_turn).count("你能联网"), 1)
                self.deltas.clear()

    def test_split_protocol_stream_never_reaches_ui_and_never_retries(self):
        for raw in (StripFakeToolCallsTest._DSML, "我来找。" + StripFakeToolCallsTest._DSML,
                    "<｜｜DSML｜｜invoke name='web_fetch'>", "<｜｜DSML｜｜tool_"):
            with self.subTest(raw=raw):
                def stream(messages, **kwargs):
                    for char in raw:
                        kwargs["on_delta"](char)
                        self.assertEqual(self.deltas, [])
                    return raw
                with self.assertRaises(ToolReplyError):
                    run_tool_loop_with_fallback(
                        [], registry=self.registry, complete_fn=self.tool_reply,
                        stream_fn=stream, plain_stream=lambda _: self.fail("extra request"),
                        max_rounds=1, on_delta=self.deltas.append,
                    )
        self.assertEqual(len(self.executed), 4)

    def test_search_success_then_failure_keeps_evidence_and_latest_year(self):
        pending, finals = [], []

        def checkpoint():
            incoming = list(pending)
            pending.clear()
            return incoming

        def complete(messages, **kwargs):
            if not self.requests:
                return self.tool_reply(messages, **kwargs)
            self.requests.append((list(messages), kwargs))
            pending.append({"role": "user", "content": "2027年考"})
            raise TimeoutError("endpoint timed out")

        result = run_tool_loop_with_fallback(
            [{"role": "user", "content": "收集四川专升本计算机资料"}],
            registry=self.registry, complete_fn=complete, stream_fn=None,
            plain_stream=lambda msgs: finals.append(msgs) or "旧资料可参考，2027 年要求尚未核实。",
            max_rounds=4, on_checkpoint=checkpoint, on_delta=self.deltas.append,
        )
        self.assertEqual(len(self.executed), 1)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(finals), 1)
        self.assertEqual([m["role"] for m in finals[0]], ["user", "assistant", "tool", "user", "system"])
        self.assertIn("https://example.test/sc", finals[0][2]["content"])
        self.assertEqual(finals[0][3]["content"], "2027年考")
        self.assertEqual(self.deltas, [result])

    def test_invalid_normal_legacy_and_fallback_replies_never_execute_text(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                fallbacks = []
                raw = StripFakeToolCallsTest._DSML
                with self.assertRaises(ToolReplyError):
                    run_tool_loop_with_fallback(
                        [], registry=self.registry,
                        complete_fn=lambda *_a, **_k: raw if legacy else ChatCompletionResult(content=raw),
                        stream_fn=None, plain_stream=lambda msgs: fallbacks.append(msgs) or raw,
                        max_rounds=4, on_delta=self.deltas.append,
                    )
                self.assertEqual(len(fallbacks), 1)
        self.assertEqual(self.executed, [])
        self.assertEqual(self.deltas, [])

    def test_internal_type_error_does_not_repeat_tool_request(self):
        calls, finals = [], []
        def complete(*args, **kwargs):
            calls.append(kwargs)
            raise TypeError("internal provider bug")
        run_tool_loop_with_fallback(
            [], registry=self.registry, complete_fn=complete, stream_fn=None,
            plain_stream=lambda msgs: finals.append(msgs) or "查询失败，尚未核实。", max_rounds=4,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(finals), 1)

    def test_summary_transport_failure_does_not_retry_or_publish_partial_text(self):
        def stream(messages, **kwargs):
            kwargs["on_delta"]("unfinished")
            raise TimeoutError("interrupted stream")
        with self.assertRaises(TimeoutError):
            run_tool_loop_with_fallback(
                [], registry=self.registry, complete_fn=self.tool_reply, stream_fn=stream,
                plain_stream=lambda _: self.fail("extra request"), max_rounds=1,
                on_delta=self.deltas.append,
            )
        self.assertEqual(len(self.executed), 1)
        self.assertEqual(self.deltas, [])

    def test_complete_finalization_rejects_structured_calls_without_execution(self):
        with self.assertRaises(ToolReplyError):
            run_tool_loop_with_fallback(
                [], registry=self.registry, complete_fn=self.tool_reply, stream_fn=None,
                plain_stream=lambda _: self.fail("extra request"), max_rounds=1,
                on_delta=self.deltas.append,
            )
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("tools", self.requests[-1][1])
        self.assertEqual(len(self.executed), 1)
        self.assertEqual(self.deltas, [])

    def test_cancel_during_summary_discards_buffer_and_skips_fallback(self):
        stopped = [False]
        def stream(messages, **kwargs):
            kwargs["on_delta"]("unfinished")
            stopped[0] = True
            return "unfinished"
        result = run_tool_loop_with_fallback(
            [], registry=self.registry, complete_fn=self.tool_reply, stream_fn=stream,
            plain_stream=lambda _: self.fail("extra request"), max_rounds=1,
            on_delta=self.deltas.append, should_stop=lambda: stopped[0],
        )
        self.assertEqual(result, "")
        self.assertEqual(self.deltas, [])

    def test_last_round_still_requires_approval(self):
        executed, finals = [], []
        self.registry.register(ToolSpec(
            name="save_document", description="write", parameters={},
            handler=lambda _: executed.append(True), requires_confirmation=True,
        ))
        result = run_tool_loop(
            [], registry=self.registry,
            complete_fn=lambda *_a, **_k: ChatCompletionResult(tool_calls=[ToolCall("save", "save_document")]),
            stream_fn=lambda msgs, **_k: finals.append(msgs) or "未保存，用户未授权。",
            max_rounds=1, request_approval=lambda _: {"decision": "reject"},
        )
        self.assertEqual(executed, [])
        self.assertIn("未保存", result)
        self.assertIn("User rejected", next(m for m in finals[0] if m["role"] == "tool")["content"])


if __name__ == "__main__":
    unittest.main()
