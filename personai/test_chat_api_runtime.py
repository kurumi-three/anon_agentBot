from __future__ import annotations

import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from personai.agent.runtime import RuntimeBusyError, RuntimeEvents, RuntimeRequest
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter


def _request(*, provider_id: str = "") -> RuntimeRequest:
    return RuntimeRequest(
        session_id="session-1",
        turn_id="turn-1",
        target={
            "id": "target-1",
            "memberId": "member-1",
            "providerId": provider_id,
        },
        messages=[{"role": "user", "content": "hello"}],
        max_tokens=100,
        timeout=2.0,
    )


class ChatApiRuntimeAdapterTest(unittest.TestCase):
    def test_storage_cleanup_error_still_finishes_runtime_as_failed(self) -> None:
        statuses, errors = [], []
        adapter = ChatApiRuntimeAdapter(
            stream_fn=lambda *_a, **_k: "unused", resolve_default=lambda _: object(), tools_enabled=False,
        )
        handle = adapter.create(_request(), RuntimeEvents(on_error=errors.append, on_finished=statuses.append))
        handle._controls = Mock()
        handle._controls.checkpoint.side_effect = RuntimeError("database unavailable")
        handle._controls.close.side_effect = RuntimeError("cleanup unavailable")
        handle.start()
        self.assertTrue(handle.wait(2))
        self.assertEqual(statuses, ["failed"])
        self.assertIn("database unavailable", errors[0])
        self.assertIn("cleanup unavailable", errors[0])

    def test_pet_refreshes_role_and_memory_for_followup_on_worker_thread(self) -> None:
        seen, prompts, statuses = [], [], []
        main_thread = threading.get_ident()

        def build_prompt(*, user_message):
            prompts.append((user_message, threading.get_ident()))
            return f"Current pet role and relevant memory: {user_message}"

        def stream(messages, **kwargs):
            seen.append(messages)
            return "result"

        adapter = ChatApiRuntimeAdapter(stream_fn=stream, resolve_default=lambda _mode: object(),
                                        tools_enabled=False)
        request = replace(_request(), target={"assistantId": "pet"}, messages=[
            {"role": "system", "content": "Obsolete worker persona"},
            {"role": "user", "content": "First task"},
        ])
        with patch("personai.prompt_builder.build_system_prompt", side_effect=build_prompt):
            first = adapter.create(request, RuntimeEvents(on_finished=statuses.append))
            first.start()
            self.assertTrue(first.wait(3))
            following = replace(request, messages=request.messages + [
                {"role": "assistant", "content": "result"},
                {"role": "user", "content": "Follow up"},
            ])
            second = adapter.send_input(first, following, RuntimeEvents(on_finished=statuses.append))
            second.start()
            self.assertTrue(second.wait(3))
        self.assertEqual(statuses, ["completed", "completed"])
        self.assertEqual([p[0] for p in prompts], ["First task", "Follow up"])
        self.assertTrue(all(p[1] != main_thread for p in prompts))
        self.assertIn("relevant memory: Follow up", seen[1][0]["content"])
        self.assertNotIn("Obsolete worker persona", str(seen))
        self.assertEqual([m["content"] for m in seen[1][1:]], ["First task", "result", "Follow up"])
        self.assertEqual(request.messages[0]["content"], "Obsolete worker persona")

    def test_delta_order_and_single_final_message_are_normalized(self) -> None:
        calls = []

        def stream(messages, **kwargs):
            self.assertEqual(messages[0]["content"], "hello")
            kwargs["on_delta"]("A")
            kwargs["on_delta"]("B")
            return "AB"

        adapter = ChatApiRuntimeAdapter(
            stream_fn=stream,
            resolve_default=lambda _mode: object(),
        )
        events = RuntimeEvents(
            on_started=lambda: calls.append(("started", "")),
            on_delta=lambda text: calls.append(("delta", text)),
            on_message=lambda text: calls.append(("message", text)),
            on_finished=lambda status: calls.append(("finished", status)),
        )

        handle = adapter.create(_request(), events)
        handle.start()
        self.assertTrue(handle.wait(2.0))

        self.assertEqual(
            calls,
            [
                ("started", ""),
                ("delta", "A"),
                ("delta", "B"),
                ("message", "AB"),
                ("finished", "completed"),
            ],
        )

    def test_cancel_stops_active_stream_without_final_message(self) -> None:
        entered = threading.Event()
        calls = []

        def stream(_messages, **kwargs):
            entered.set()
            while not kwargs["should_stop"]():
                entered.wait(0.01)
            return ""

        adapter = ChatApiRuntimeAdapter(
            stream_fn=stream,
            resolve_default=lambda _mode: object(),
        )
        handle = adapter.create(
            _request(),
            RuntimeEvents(
                on_message=lambda text: calls.append(("message", text)),
                on_finished=lambda status: calls.append(("finished", status)),
            ),
        )
        handle.start()
        self.assertTrue(entered.wait(1.0))

        adapter.cancel(handle)
        self.assertTrue(handle.wait(2.0))

        self.assertEqual(calls, [("finished", "cancelled")])

    def test_missing_explicit_provider_is_a_clear_runtime_failure(self) -> None:
        errors = []
        statuses = []
        adapter = ChatApiRuntimeAdapter(
            stream_fn=lambda *_args, **_kwargs: "unused",
            resolve_by_id=lambda _provider_id: None,
            resolve_default=lambda _mode: object(),
        )
        handle = adapter.create(
            _request(provider_id="missing-provider"),
            RuntimeEvents(
                on_error=errors.append,
                on_finished=statuses.append,
            ),
        )

        handle.start()
        self.assertTrue(handle.wait(2.0))

        self.assertEqual(statuses, ["failed"])
        self.assertIn("missing-provider", errors[0])

    def test_send_input_rejects_a_live_previous_handle(self) -> None:
        entered = threading.Event()

        def stream(_messages, **kwargs):
            entered.set()
            while not kwargs["should_stop"]():
                entered.wait(0.01)
            return ""

        adapter = ChatApiRuntimeAdapter(
            stream_fn=stream,
            resolve_default=lambda _mode: object(),
        )
        handle = adapter.create(_request(), RuntimeEvents())
        handle.start()
        self.assertTrue(entered.wait(1.0))

        with self.assertRaises(RuntimeBusyError):
            adapter.send_input(handle, _request(), RuntimeEvents())

        adapter.cancel(handle)
        self.assertTrue(handle.wait(2.0))


if __name__ == "__main__":
    unittest.main()
