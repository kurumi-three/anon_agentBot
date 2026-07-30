from __future__ import annotations

import threading
import unittest

from personai.agent_runtime import RuntimeBusyError, RuntimeEvents, RuntimeRequest
from personai.runtimes.chat_api import ChatApiRuntimeAdapter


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
