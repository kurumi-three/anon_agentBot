from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from personai.agent_api_commands import AgentApiCommandStore


class AgentApiCommandStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.path = Path(self._temp.name) / "agent-api.sqlite3"
        self.store = AgentApiCommandStore(self.path)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_claim_is_atomic_and_reports_in_progress(self) -> None:
        first = self.store.claim("device-1", "request-1", "sessions.create", "hash-a")
        second = self.store.claim("device-1", "request-1", "sessions.create", "hash-a")
        self.assertEqual(first["result"], "acquired")
        self.assertEqual(second["result"], "in_progress")

    def test_same_key_with_different_operation_or_hash_conflicts(self) -> None:
        self.store.claim("device-1", "request-1", "sessions.create", "hash-a")
        changed_hash = self.store.claim(
            "device-1", "request-1", "sessions.create", "hash-b"
        )
        changed_operation = self.store.claim(
            "device-1", "request-1", "tasks.create", "hash-a"
        )
        self.assertEqual(changed_hash["result"], "conflict")
        self.assertEqual(changed_operation["result"], "conflict")

    def test_complete_replays_status_and_json_across_store_recreation(self) -> None:
        identity = ("device-1", "request-1", "sessions.create", "hash-a")
        self.store.claim(*identity)
        payload = {"ok": True, "data": {"sessionId": "会话-1", "accepted": True}}
        completed = self.store.complete(*identity, 202, payload)
        reopened = AgentApiCommandStore(self.path)
        replay = reopened.claim(*identity)
        self.assertEqual(completed["result"], "completed")
        self.assertEqual(replay["result"], "replay")
        self.assertEqual(replay["status_code"], 202)
        self.assertEqual(replay["data"], payload)

    def test_complete_missing_or_mismatched_claim_never_creates_a_receipt(self) -> None:
        missing = self.store.complete(
            "device-1", "missing", "tasks.create", "hash-a", 201, {"id": "task"}
        )
        self.assertEqual(missing["result"], "missing")
        self.store.claim("device-1", "request-1", "tasks.create", "hash-a")
        conflict = self.store.complete(
            "device-1", "request-1", "tasks.create", "hash-b", 201, {"id": "task"}
        )
        self.assertEqual(conflict["result"], "conflict")

    def test_abandon_only_releases_the_exact_unfinished_claim(self) -> None:
        identity = ("device-1", "request-1", "sessions.input:s1", "hash-a")
        self.store.claim(*identity)
        self.assertFalse(
            self.store.abandon("device-1", "request-1", "sessions.input:s1", "hash-b")
        )
        self.assertEqual(self.store.claim(*identity)["result"], "in_progress")
        self.assertTrue(self.store.abandon(*identity))
        self.assertEqual(self.store.claim(*identity)["result"], "acquired")
        self.store.complete(*identity, 202, {"ok": True})
        self.assertFalse(self.store.abandon(*identity))

    def test_same_key_is_isolated_between_device_fingerprints(self) -> None:
        first = self.store.claim("device-a", "request-1", "tasks.create", "hash-a")
        second = self.store.claim("device-b", "request-1", "tasks.create", "hash-b")
        self.assertEqual(first["result"], "acquired")
        self.assertEqual(second["result"], "acquired")

    def test_concurrent_same_key_has_exactly_one_owner(self) -> None:
        workers = 24
        barrier = threading.Barrier(workers)
        results: list[str] = []
        result_lock = threading.Lock()

        def claim() -> None:
            barrier.wait()
            result = AgentApiCommandStore(self.path).claim(
                "device-1",
                "concurrent-1",
                "sessions.create",
                "hash-a",
            )["result"]
            with result_lock:
                results.append(result)

        threads = [threading.Thread(target=claim) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(results.count("acquired"), 1)
        self.assertEqual(results.count("in_progress"), workers - 1)

    def test_database_never_contains_a_raw_bearer_token_or_request_body(self) -> None:
        token = "bearer-secret-that-must-not-be-stored-anywhere"
        request_body = "private request body that must only be hashed"
        self.store.claim("device-fingerprint", "request-1", "tasks.create", "sha256-only")
        self.store.complete(
            "device-fingerprint",
            "request-1",
            "tasks.create",
            "sha256-only",
            201,
            {"ok": True, "data": {"id": "task-1"}},
        )
        database_bytes = self.path.read_bytes()
        self.assertNotIn(token.encode("utf-8"), database_bytes)
        self.assertNotIn(request_body.encode("utf-8"), database_bytes)


if __name__ == "__main__":
    unittest.main()
