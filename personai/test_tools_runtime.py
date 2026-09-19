from __future__ import annotations

import unittest
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from personai.agent_runtime import RuntimeEvents, RuntimeRequest
from personai.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolResult, ToolSpec


def _request() -> RuntimeRequest:
    return RuntimeRequest(
        session_id="session-1",
        turn_id="turn-1",
        target={
            "id": "target-1",
            "memberId": "member-1",
            "providerId": "",
            "capabilities": {"tools": True, "streaming": True, "cancel": True},
        },
        messages=[{"role": "user", "content": "我在干什么"}],
        max_tokens=100,
        timeout=2.0,
    )


class ChatApiToolsRuntimeTest(unittest.TestCase):
    def test_tool_loop_on_runtime_when_enabled(self) -> None:
        calls = []
        state = {"n": 0}

        def stream(messages, **kwargs):
            # final stream after tools
            kwargs["on_delta"]("你在")
            kwargs["on_delta"]("写代码")
            return "你在写代码"

        def complete(messages, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                return ChatCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="get_screen_summary",
                            arguments={},
                            arguments_raw="{}",
                        )
                    ],
                    raw_message={
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "get_screen_summary",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    },
                )
            return ChatCompletionResult(content="你在写代码")

        adapter = ChatApiRuntimeAdapter(
            stream_fn=stream,
            complete_fn=complete,
            resolve_default=lambda _mode: object(),
            tools_enabled=True,
        )
        events = RuntimeEvents(
            on_started=lambda: calls.append(("started", "")),
            on_delta=lambda text: calls.append(("delta", text)),
            on_message=lambda text: calls.append(("message", text)),
            on_interaction=lambda payload: calls.append(("interaction", payload.get("name", ""))),
            on_finished=lambda status: calls.append(("finished", status)),
        )
        handle = adapter.create(_request(), events)
        handle.start()
        self.assertTrue(handle.wait(3.0))

        kinds = [c[0] for c in calls]
        self.assertIn("started", kinds)
        self.assertIn("message", kinds)
        self.assertIn("finished", kinds)
        self.assertEqual(calls[-2], ("message", "你在写代码"))
        self.assertEqual(calls[-1], ("finished", "completed"))
        # tool interaction emitted
        self.assertTrue(any(c[0] == "interaction" for c in calls))

    def test_tools_disabled_uses_plain_stream(self) -> None:
        calls = []

        def stream(messages, **kwargs):
            kwargs["on_delta"]("hi")
            return "hi"

        adapter = ChatApiRuntimeAdapter(
            stream_fn=stream,
            complete_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no complete")),
            resolve_default=lambda _mode: object(),
            tools_enabled=False,
        )
        handle = adapter.create(
            _request(),
            RuntimeEvents(
                on_delta=lambda t: calls.append(t),
                on_message=lambda t: calls.append(("msg", t)),
                on_finished=lambda s: calls.append(("fin", s)),
            ),
        )
        handle.start()
        self.assertTrue(handle.wait(2.0))
        self.assertIn("hi", calls)
        self.assertIn(("msg", "hi"), calls)

    def test_confirmation_blocks_until_runtime_receives_response(self) -> None:
        registry = ToolRegistry()
        executed = []
        registry.register(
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
        state = {"count": 0}
        waiting = Event()
        interactions = []

        def complete(_messages, **_kwargs):
            self.assertIn("PET ROLE AND MEMORY", _messages[0]["content"])
            state["count"] += 1
            if state["count"] == 1:
                return ChatCompletionResult(
                    tool_calls=[ToolCall(id="c1", name="write_change", arguments={})]
                )
            return ChatCompletionResult(content="done")

        def on_interaction(payload):
            interactions.append(payload)
            if payload.get("type") == "confirmation" and payload.get("status") == "waiting":
                waiting.set()

        adapter = ChatApiRuntimeAdapter(
            stream_fn=lambda *_args, **_kwargs: "done",
            complete_fn=complete,
            resolve_default=lambda _mode: object(),
            tools_enabled=True,
        )
        with (
            patch("personai.tools.registry.get_default_registry", return_value=registry),
            patch("personai.prompt_builder.build_system_prompt", return_value="PET ROLE AND MEMORY"),
        ):
            handle = adapter.create(
                replace(_request(), target={"assistantId": "pet"}),
                RuntimeEvents(on_interaction=on_interaction),
            )
            handle.start()
            self.assertTrue(waiting.wait(1.0))
            self.assertTrue(handle.is_alive())
            self.assertEqual(executed, [])
            interaction_id = interactions[-1]["interactionId"]
            response = handle.respond_interaction(interaction_id, "approve")
            self.assertTrue(response["ok"])
            self.assertTrue(handle.wait(2.0))

        self.assertEqual(executed, [True])
        self.assertTrue(any(item.get("status") == "approved" for item in interactions))


if __name__ == "__main__":
    unittest.main()
