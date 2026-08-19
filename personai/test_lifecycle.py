from __future__ import annotations

import unittest

from personai.lifecycle import ApplicationLifecycle


class ApplicationLifecycleTests(unittest.TestCase):
    def test_stoppers_run_once_in_order_and_one_failure_does_not_block_rest(
        self,
    ) -> None:
        calls: list[str] = []
        lifecycle = ApplicationLifecycle()
        lifecycle.add("first", lambda: calls.append("first"))

        def fail() -> None:
            calls.append("fail")
            raise RuntimeError("boom")

        lifecycle.add("failure", fail)
        lifecycle.add("last", lambda: calls.append("last"))

        lifecycle.shutdown()
        lifecycle.shutdown()

        self.assertEqual(calls, ["first", "fail", "last"])
        self.assertTrue(lifecycle.did_shutdown)

    def test_registration_after_shutdown_is_rejected(self) -> None:
        lifecycle = ApplicationLifecycle()
        lifecycle.shutdown()
        with self.assertRaises(RuntimeError):
            lifecycle.add("late", lambda: None)


if __name__ == "__main__":
    unittest.main()
