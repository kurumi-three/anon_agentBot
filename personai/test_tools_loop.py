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
