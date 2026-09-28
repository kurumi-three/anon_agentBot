from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from personai.agent.api import AgentEventBroker, create_agent_api_app
from personai.agent.api_commands import AgentApiCommandStore
from personai.agent.runtime import (
    AgentTargetDisabled,
    AgentTargetNotFound,
    RuntimeAdapterNotFound,
    RuntimeBusyError,
    RuntimeLaunchError,
)
from personai.event_bus import EventBus


API_PREFIX = "/api/v1"
API_TOKEN = "api-test-token-that-must-never-be-returned"
PROVIDER_SECRET = "provider-key-that-must-never-be-returned"


class MutableClock:
    def __init__(self, value: float = 1_000.0) -> None:
        self.value = float(value)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


class FakeHost:
    def __init__(self) -> None:
        self.targets = [
            {
                "id": "target-1",
                "memberId": "member-1",
                "name": "Architect",
                "runtimeKind": "chat-api",
                "providerId": "provider-1",
                "defaultModel": "model-1",
                "enabled": True,
                "capabilities": {"streaming": True, "cancel": True},
                # Hostile fields verify the transport response allow-list.
                "apiKey": PROVIDER_SECRET,
                "providerConfig": {"token": PROVIDER_SECRET},
            }
        ]
        self.start_calls: list[tuple[str, dict]] = []
        self.input_calls: list[tuple[str, str, dict]] = []
        self.cancel_calls: list[str] = []
        self.start_error: Exception | None = None
        self.input_errors: dict[str, Exception] = {}
        self.busy_session_ids = {"session-busy"}
        self.cancel_results: dict[str, dict] = {
            "session-active": {
                "ok": True,
                "reason": "cancel_requested",
                "sessionId": "session-active",
                "turnIds": ["turn-active"],
            },
            "session-done": {
                "ok": False,
                "reason": "not_running",
                "sessionId": "session-done",
                "status": "completed",
            },
            "session-unavailable": {
                "ok": False,
                "reason": "controller_unavailable",
                "sessionId": "session-unavailable",
                "status": "running",
            },
            "session-cancel-failed": {
                "ok": False,
                "reason": "cancel_failed",
                "sessionId": "session-cancel-failed",
                "error": f"provider failed with {PROVIDER_SECRET}",
            },
        }
        self.sessions: dict[str, dict] = {}

    def list_agent_targets(self) -> list[dict]:
        return copy.deepcopy(self.targets)

    def get_agent_target(self, target_id: str) -> dict | None:
        return next(
            (
                copy.deepcopy(target)
                for target in self.targets
                if target["id"] == target_id
            ),
            None,
        )

    def get_session(self, session_id: str) -> dict | None:
        session = self.sessions.get(session_id)
        return copy.deepcopy(session) if session is not None else None

    def has_runtime(self, session_id: str) -> bool:
        return session_id in self.busy_session_ids

    def start_agent(self, target_id: str, **kwargs) -> dict:
        self.start_calls.append((target_id, copy.deepcopy(kwargs)))
        if self.start_error is not None:
            raise self.start_error
        return {
            "session": {
                "id": "session-created",
                "kind": "agent",
                "status": "running",
                "agent_target_id": target_id,
            },
            "turn": {"id": "turn-created", "status": "running"},
            "target": self.get_agent_target(target_id),
            "sessionId": "session-created",
            "turnId": "turn-created",
            "targetId": target_id,
            "runtimeKind": "chat-api",
            "duplicate": False,
            "runtimeStarted": True,
        }

    def send_input(self, session_id: str, content: str, **kwargs) -> dict:
        self.input_calls.append((session_id, content, copy.deepcopy(kwargs)))
        error = self.input_errors.get(session_id)
        if error is not None:
            raise error
        return {
            "session": copy.deepcopy(self.sessions.get(session_id, {})),
            "turn": {"id": "turn-input", "status": "running"},
            "target": self.get_agent_target("target-1"),
            "sessionId": session_id,
            "turnId": "turn-input",
            "targetId": "target-1",
            "runtimeKind": "chat-api",
            "duplicate": False,
            "runtimeStarted": True,
        }

    def cancel_session(self, session_id: str) -> dict:
        self.cancel_calls.append(session_id)
        return copy.deepcopy(
            self.cancel_results.get(
                session_id,
                {"ok": False, "reason": "not_found", "sessionId": session_id},
            )
        )


class FakeSessionService:
    def __init__(self) -> None:
        base_agent = {
            "id": "session-idle",
            "kind": "agent",
            "title": "Idle agent",
            "status": "completed",
            "agent_target_id": "target-1",
            "runtime_kind": "chat-api",
        }
        self.cards = [
            {
                **base_agent,
                "participantCount": 1,
                "messageCount": 2,
                "latestVersion": 2,
            }
        ]
        self.details: dict[str, dict] = {
            "session-idle": self._detail(base_agent),
            "session-busy": self._detail(
                {**base_agent, "id": "session-busy", "status": "running"}
            ),
            "session-active": self._detail(
                {**base_agent, "id": "session-active", "status": "running"}
            ),
            "session-done": self._detail(
                {**base_agent, "id": "session-done", "status": "completed"}
            ),
            "session-unavailable": self._detail(
                {**base_agent, "id": "session-unavailable", "status": "running"}
            ),
            "session-cancel-failed": self._detail(
                {**base_agent, "id": "session-cancel-failed", "status": "running"}
            ),
            "discussion-root": self._detail(
                {
                    "id": "discussion-root",
                    "kind": "discussion",
                    "title": "Two agents",
                    "status": "completed",
                    "agent_target_id": "",
                    "runtime_kind": "",
                },
                participants=[
                    {"id": "member-1", "name": "Architect"},
                    {"id": "member-2", "name": "Reviewer"},
                ],
            ),
        }
        self.updates = {
            "session-idle": {
                "sessionId": "session-idle",
                "status": "completed",
                "messages": [
                    {
                        "id": "message-2",
                        "version": 2,
                        "role": "assistant",
                        "kind": "response",
                        "content": "Done",
                    }
                ],
                "nextVersion": 2,
                "latestVersion": 2,
                "hasMore": False,
            }
        }
        self.list_calls: list[dict] = []
        self.detail_calls: list[tuple[str, dict]] = []
        self.update_calls: list[tuple[str, dict]] = []

    @staticmethod
    def _detail(session: dict, participants: list[dict] | None = None) -> dict:
        return {
            "session": {**copy.deepcopy(session), "provider_api_key": PROVIDER_SECRET},
            "cancellable": session.get("status") == "running",
            "participants": copy.deepcopy(
                participants
                if participants is not None
                else [{"id": "member-1", "name": "Architect"}]
            ),
            "turns": [{"id": "turn-1", "status": "completed"}],
            "children": [],
            "relatedSessions": [],
            "handoffs": [],
            "resources": [
                {
                    "id": "resource-1",
                    "kind": "file",
                    "uri": "E:/private/context.md",
                    "name": "context.md",
                    "owner_session_id": str(session.get("id") or ""),
                    "content": "arbitrary local file contents must not cross the API",
                }
            ],
            "messages": [
                {
                    "id": "message-1",
                    "version": 1,
                    "role": "user",
                    "kind": "prompt",
                    "content": "Review it",
                }
            ],
            "paging": {
                "afterVersion": 0,
                "nextVersion": 1,
                "latestVersion": 1,
                "hasMore": False,
            },
            "counts": {
                "participants": len(participants or [None]),
                "turns": 1,
                "messages": 1,
                "children": 0,
                "relatedSessions": 0,
                "handoffs": 0,
                "resources": 1,
            },
        }

    def list_session_cards(self, **kwargs) -> list[dict]:
        self.list_calls.append(copy.deepcopy(kwargs))
        return copy.deepcopy(self.cards)

    def session_snapshot(self, **kwargs) -> dict:
        return {
            "counts": {
                "total": 1,
                "running": 0,
                "completed": 1,
                "failed": 0,
                "cancelled": 0,
                "byKind": {"agent": 1},
            },
            "sessions": copy.deepcopy(self.cards),
        }

    def get_session_detail(self, session_id: str, **kwargs) -> dict | None:
        self.detail_calls.append((session_id, copy.deepcopy(kwargs)))
        detail = self.details.get(session_id)
        return copy.deepcopy(detail) if detail is not None else None

    def get_session_updates(self, session_id: str, **kwargs) -> dict | None:
        self.update_calls.append((session_id, copy.deepcopy(kwargs)))
        updates = self.updates.get(session_id)
        return copy.deepcopy(updates) if updates is not None else None


class FakeTaskService:
    def __init__(self) -> None:
        self.tasks = [
            {
                "id": "task-existing",
                "title": "Existing",
                "desc": "Already in the inbox",
                "status": "pending",
            }
        ]
        self.create_calls: list[tuple[str, str, dict]] = []

    def list_tasks(self) -> list[dict]:
        return copy.deepcopy(self.tasks)

    def task_snapshot(self) -> dict:
        return {
            "tasks": copy.deepcopy(self.tasks),
            "counts": {
                "total": len(self.tasks),
                "pending": len(self.tasks),
                "done": 0,
                "error": 0,
            },
        }

    def create_task(self, title: str = "", desc: str = "", **kwargs) -> dict:
        self.create_calls.append((title, desc, copy.deepcopy(kwargs)))
        task = {
            "id": "task-created",
            "title": str(title),
            "desc": str(desc),
            "status": "pending",
            "result": "",
            "pos": [200, 200],
            "lodgePos": None,
        }
        self.tasks.append(task)
        return copy.deepcopy(task)


class AgentApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.clock = MutableClock()
        self.bus = EventBus()
        self.host = FakeHost()
        self.sessions = FakeSessionService()
        self.tasks = FakeTaskService()
        self.host.sessions = {
            session_id: copy.deepcopy(detail["session"])
            for session_id, detail in self.sessions.details.items()
        }
        self.command_store_path = Path(self._tmp.name) / "agent-api-commands.sqlite3"
        self.command_store = AgentApiCommandStore(self.command_store_path)
        self.app = None
        self.client = None
        self._client_context = None
        self._open_client()

    def tearDown(self) -> None:
        self._close_client()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def _open_client(
        self,
        *,
        host: FakeHost | None = None,
        queue_size: int = 8,
        reopen_command_store: bool = False,
    ) -> None:
        self.host = host or self.host
        if reopen_command_store:
            self.command_store = AgentApiCommandStore(self.command_store_path)
        self.app = create_agent_api_app(
            api_token=API_TOKEN,
            host=self.host,
            session_service=self.sessions,
            task_service=self.tasks,
            event_source=self.bus,
            command_store=self.command_store,
            ws_queue_size=queue_size,
            clock=self.clock,
        )
        # Unknown production exceptions must be observed through the public
        # 500 envelope so the test can assert that traceback/secrets stay out.
        self._client_context = TestClient(
            self.app,
            raise_server_exceptions=False,
        )
        self.client = self._client_context.__enter__()

    def _close_client(self) -> None:
        if self._client_context is not None:
            self._client_context.__exit__(None, None, None)
        self._client_context = None
        self.client = None

    @staticmethod
    def _auth(**extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {API_TOKEN}", **extra}

    def _assert_error(self, response, status: int, code: str) -> dict:
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], code)
        self.assertTrue(body.get("requestId"))
        self.assertEqual(response.headers["x-request-id"], body["requestId"])
        return body

    def _issue_ticket(self) -> str:
        response = self.client.post(
            f"{API_PREFIX}/auth/ws-ticket",
            headers=self._auth(),
        )
        self.assertIn(response.status_code, {200, 201}, response.text)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["expiresIn"], 30)
        ticket = body["data"]["ticket"]
        self.assertTrue(ticket)
        self.assertNotEqual(ticket, API_TOKEN)
        return ticket

    def test_health_is_unauthenticated_and_exposes_only_minimal_metadata(self) -> None:
        response = self.client.get(f"{API_PREFIX}/health")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["status"], "ok")
        self.assertLessEqual(
            set(body["data"]),
            {"status", "service", "apiVersion"},
        )
        serialized = response.text.lower()
        for forbidden in (
            "token",
            "api-test-token",
            "host",
            "port",
            "allowlan",
            "provider",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertTrue(response.headers.get("x-request-id"))

    def test_app_rejects_weak_tokens_and_non_finite_runtime_numbers(self) -> None:
        with self.assertRaises(ValueError):
            create_agent_api_app(api_token="short")
        before = len(self.host.start_calls)
        response = self.client.post(
            f"{API_PREFIX}/sessions",
            json={
                "targetId": "target-1",
                "content": "Do not launch",
                "clientRequestId": "nan-timeout-1",
                "timeout": "NaN",
            },
            headers=self._auth(),
        )
        self._assert_error(response, 422, "invalid_parameter")
        self.assertEqual(len(self.host.start_calls), before)

    def test_business_routes_require_a_valid_bearer_token(self) -> None:
        missing = self.client.get(f"{API_PREFIX}/sessions")
        self._assert_error(missing, 401, "authentication_required")

        invalid = self.client.get(
            f"{API_PREFIX}/me",
            headers={"Authorization": "Bearer definitely-wrong"},
        )
        self._assert_error(invalid, 401, "invalid_token")

        valid = self.client.get(f"{API_PREFIX}/me", headers=self._auth())
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertTrue(valid.json()["ok"])
        self.assertNotIn(API_TOKEN, valid.text)

    def test_request_id_is_echoed_and_generated_for_every_response(self) -> None:
        wanted = "mobile-request-0007"
        supplied = self.client.get(
            f"{API_PREFIX}/sessions/missing",
            headers=self._auth(**{"X-Request-ID": wanted}),
        )
        body = self._assert_error(supplied, 404, "session_not_found")
        self.assertEqual(supplied.headers["x-request-id"], wanted)
        self.assertEqual(body["requestId"], wanted)

        generated = self.client.get(f"{API_PREFIX}/sessions", headers=self._auth())
        self.assertEqual(generated.status_code, 200)
        self.assertTrue(generated.headers.get("x-request-id"))

    def test_chunked_request_body_is_rejected_at_the_streaming_limit(self) -> None:
        before = len(self.host.start_calls)

        def oversized_body():
            yield b'{"targetId":"target-1","content":"'
            for _ in range(70):
                yield b"x" * 1024
            yield b'","clientRequestId":"oversized-1"}'

        response = self.client.post(
            f"{API_PREFIX}/sessions",
            content=oversized_body(),
            headers={
                **self._auth(),
                "Content-Type": "application/json",
                "Transfer-Encoding": "chunked",
            },
        )
        self._assert_error(response, 413, "request_too_large")
        self.assertEqual(len(self.host.start_calls), before)

    def test_session_list_overview_detail_updates_and_not_found(self) -> None:
        listing = self.client.get(
            f"{API_PREFIX}/sessions",
            params={
                "status": "completed",
                "kind": "agent",
                "includeChildren": "true",
                "limit": 25,
            },
            headers=self._auth(),
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            listing.json()["data"]["sessions"][0]["id"],
            "session-idle",
        )
        self.assertEqual(
            self.sessions.list_calls[-1],
            {
                "status": "completed",
                "kind": "agent",
                "include_children": True,
                "limit": 25,
            },
        )

        overview = self.client.get(
            f"{API_PREFIX}/sessions/overview",
            params={"recentLimit": 10},
            headers=self._auth(),
        )
        self.assertEqual(overview.status_code, 200, overview.text)
        self.assertEqual(overview.json()["data"]["counts"]["total"], 1)

        detail = self.client.get(
            f"{API_PREFIX}/sessions/session-idle",
            params={"afterVersion": 1, "messageLimit": 50, "turnLimit": 20},
            headers=self._auth(),
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["data"]["session"]["id"], "session-idle")
        self.assertEqual(
            self.sessions.detail_calls[-1],
            (
                "session-idle",
                {"after_version": 1, "message_limit": 50, "turn_limit": 20},
            ),
        )

        updates = self.client.get(
            f"{API_PREFIX}/sessions/session-idle/updates",
            params={"afterVersion": 1, "limit": 10},
            headers=self._auth(),
        )
        self.assertEqual(updates.status_code, 200, updates.text)
        self.assertEqual(updates.json()["data"]["messages"][0]["version"], 2)
        self.assertEqual(
            self.sessions.update_calls[-1],
            ("session-idle", {"after_version": 1, "limit": 10}),
        )

        missing_detail = self.client.get(
            f"{API_PREFIX}/sessions/missing",
            headers=self._auth(),
        )
        self._assert_error(missing_detail, 404, "session_not_found")
        missing_updates = self.client.get(
            f"{API_PREFIX}/sessions/missing/updates",
            headers=self._auth(),
        )
        self._assert_error(missing_updates, 404, "session_not_found")

    def test_direct_agent_create_is_accepted_and_durably_idempotent(self) -> None:
        payload = {
            "targetId": "target-1",
            "content": "Review the mobile API",
            "title": "API review",
            "clientRequestId": "create-agent-1",
        }
        first = self.client.post(
            f"{API_PREFIX}/sessions",
            json=payload,
            headers=self._auth(),
        )
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(first.json()["data"]["sessionId"], "session-created")
        self.assertEqual(len(self.host.start_calls), 1)
        target_id, call = self.host.start_calls[0]
        self.assertEqual(target_id, "target-1")
        self.assertEqual(call["content"], payload["content"])
        self.assertEqual(call["title"], payload["title"])

        first_body = first.json()
        self._close_client()
        replacement_host = FakeHost()
        replacement_host.sessions = copy.deepcopy(self.host.sessions)
        self._open_client(host=replacement_host, reopen_command_store=True)
        replay = self.client.post(
            f"{API_PREFIX}/sessions",
            json={
                "clientRequestId": "create-agent-1",
                "title": "API review",
                "content": "Review the mobile API",
                "targetId": "target-1",
            },
            headers=self._auth(),
        )
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.json()["data"], first_body["data"])
        self.assertEqual(replay.headers["idempotency-replayed"], "true")
        self.assertEqual(replacement_host.start_calls, [])

        conflict = self.client.post(
            f"{API_PREFIX}/sessions",
            json={**payload, "content": "A different request"},
            headers=self._auth(),
        )
        self._assert_error(conflict, 409, "idempotency_conflict")
        self.assertEqual(replacement_host.start_calls, [])

    def test_direct_agent_runtime_failures_have_stable_error_codes(self) -> None:
        cases = [
            (AgentTargetNotFound("missing"), 404, "target_not_found"),
            (AgentTargetDisabled("disabled"), 409, "target_disabled"),
            (RuntimeAdapterNotFound("missing adapter"), 503, "runtime_unavailable"),
            (
                RuntimeLaunchError("launch failed", session_id="s", turn_id="t"),
                502,
                "runtime_launch_failed",
            ),
        ]
        for index, (error, status, code) in enumerate(cases):
            with self.subTest(code=code):
                self.host.start_error = error
                response = self.client.post(
                    f"{API_PREFIX}/sessions",
                    json={
                        "targetId": "target-1",
                        "content": "Run",
                        "clientRequestId": f"runtime-error-{index}",
                    },
                    headers=self._auth(),
                )
                self._assert_error(response, status, code)
        self.host.start_error = None

    def test_idle_session_accepts_input_busy_and_discussion_sessions_do_not(self) -> None:
        idle = self.client.post(
            f"{API_PREFIX}/sessions/session-idle/inputs",
            json={"content": "Also check retries", "clientSubmitId": "input-1"},
            headers=self._auth(),
        )
        self.assertEqual(idle.status_code, 202, idle.text)
        self.assertEqual(idle.json()["data"]["turnId"], "turn-input")
        self.assertEqual(
            self.host.input_calls[-1][0:2],
            ("session-idle", "Also check retries"),
        )
        self.assertEqual(
            self.host.input_calls[-1][2]["client_submit_id"],
            "input-1",
        )
        calls_after_first = len(self.host.input_calls)
        replay = self.client.post(
            f"{API_PREFIX}/sessions/session-idle/inputs",
            json={"content": "Also check retries", "clientSubmitId": "input-1"},
            headers=self._auth(),
        )
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.headers.get("idempotency-replayed"), "true")
        self.assertEqual(len(self.host.input_calls), calls_after_first)
        conflict = self.client.post(
            f"{API_PREFIX}/sessions/session-idle/inputs",
            json={"content": "A different requirement", "clientSubmitId": "input-1"},
            headers=self._auth(),
        )
        self._assert_error(conflict, 409, "idempotency_conflict")
        self.assertEqual(len(self.host.input_calls), calls_after_first)

        self.host.input_errors["session-busy"] = RuntimeBusyError("busy")
        busy = self.client.post(
            f"{API_PREFIX}/sessions/session-busy/inputs",
            json={"content": "Interrupt", "clientSubmitId": "input-busy"},
            headers=self._auth(),
        )
        self._assert_error(busy, 409, "session_busy")
        self.host.input_errors.pop("session-busy")
        retry_after_busy = self.client.post(
            f"{API_PREFIX}/sessions/session-busy/inputs",
            json={"content": "Interrupt", "clientSubmitId": "input-busy"},
            headers=self._auth(),
        )
        self.assertEqual(retry_after_busy.status_code, 202, retry_after_busy.text)

        before = len(self.host.input_calls)
        discussion = self.client.post(
            f"{API_PREFIX}/sessions/discussion-root/inputs",
            json={"content": "Change scope", "clientSubmitId": "input-discussion"},
            headers=self._auth(),
        )
        self._assert_error(discussion, 422, "unsupported_session_type")
        self.assertEqual(len(self.host.input_calls), before)

        missing = self.client.post(
            f"{API_PREFIX}/sessions/missing/inputs",
            json={"content": "Hello", "clientSubmitId": "input-missing"},
            headers=self._auth(),
        )
        self._assert_error(missing, 404, "session_not_found")

    def test_empty_input_is_rejected_before_calling_the_host(self) -> None:
        response = self.client.post(
            f"{API_PREFIX}/sessions/session-idle/inputs",
            json={"content": "   ", "clientSubmitId": "empty-input"},
            headers=self._auth(),
        )
        self._assert_error(response, 422, "input_empty")
        self.assertEqual(self.host.input_calls, [])

    def test_cancel_reason_is_mapped_to_transport_status_and_error_code(self) -> None:
        accepted = self.client.post(
            f"{API_PREFIX}/sessions/session-active/cancel",
            headers=self._auth(),
        )
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.json()["data"]["reason"], "cancel_requested")

        cases = [
            ("missing", 404, "session_not_found"),
            ("session-done", 409, "session_not_running"),
            ("session-unavailable", 409, "controller_unavailable"),
            ("session-cancel-failed", 500, "cancel_failed"),
        ]
        response = None
        for session_id, status, code in cases:
            with self.subTest(session_id=session_id):
                response = self.client.post(
                    f"{API_PREFIX}/sessions/{session_id}/cancel",
                    headers=self._auth(),
                )
                self._assert_error(response, status, code)
        self.assertNotIn(PROVIDER_SECRET, response.text)

    def test_task_list_and_create_are_mobile_inbox_operations_and_idempotent(self) -> None:
        listing = self.client.get(f"{API_PREFIX}/tasks", headers=self._auth())
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["data"]["counts"]["pending"], 1)
        self.assertEqual(listing.json()["data"]["tasks"][0]["id"], "task-existing")

        payload = {
            "title": "Check CI",
            "description": "Sent from phone",
            "clientRequestId": "create-task-1",
        }
        created = self.client.post(
            f"{API_PREFIX}/tasks",
            json=payload,
            headers=self._auth(),
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["data"]["id"], "task-created")
        self.assertEqual(len(self.tasks.create_calls), 1)
        self.assertEqual(
            self.tasks.create_calls[0][0:2],
            ("Check CI", "Sent from phone"),
        )

        replay = self.client.post(
            f"{API_PREFIX}/tasks",
            json={
                "clientRequestId": "create-task-1",
                "description": "Sent from phone",
                "title": "Check CI",
            },
            headers=self._auth(),
        )
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertEqual(replay.json()["data"], created.json()["data"])
        self.assertEqual(replay.headers["idempotency-replayed"], "true")
        self.assertEqual(len(self.tasks.create_calls), 1)

        conflict = self.client.post(
            f"{API_PREFIX}/tasks",
            json={**payload, "title": "Different task"},
            headers=self._auth(),
        )
        self._assert_error(conflict, 409, "idempotency_conflict")
        self.assertEqual(len(self.tasks.create_calls), 1)

    def test_ws_ticket_is_single_use(self) -> None:
        ticket = self._issue_ticket()
        with self.client.websocket_connect(
            f"{API_PREFIX}/events?ticket={ticket}"
        ) as socket:
            hello = socket.receive_json()
            self.assertEqual(hello["type"], "hello")
            self.assertEqual(hello["data"]["protocolVersion"], 1)

        with self.assertRaises(WebSocketDisconnect) as raised:
            with self.client.websocket_connect(
                f"{API_PREFIX}/events?ticket={ticket}"
            ) as socket:
                socket.receive_json()
        self.assertIn(raised.exception.code, {1008, 4401})

    def test_ws_ticket_expires_after_thirty_seconds(self) -> None:
        ticket = self._issue_ticket()
        self.clock.advance(30.001)

        with self.assertRaises(WebSocketDisconnect) as raised:
            with self.client.websocket_connect(
                f"{API_PREFIX}/events?ticket={ticket}"
            ) as socket:
                socket.receive_json()
        self.assertIn(raised.exception.code, {1008, 4401})

    def test_websocket_forwards_cross_thread_event_bus_events(self) -> None:
        ticket = self._issue_ticket()
        with self.client.websocket_connect(
            f"{API_PREFIX}/events?ticket={ticket}"
        ) as socket:
            hello = socket.receive_json()
            self.assertEqual(hello["type"], "hello")
            event_holder: list[dict] = []

            def publish() -> None:
                event_holder.append(
                    self.bus.publish(
                        "agent.runtime.delta",
                        {
                            "sessionId": "session-active",
                            "turnId": "turn-active",
                            "text": "chunk",
                        },
                        source="api-test-thread",
                    )
                )

            publisher = threading.Thread(target=publish)
            publisher.start()
            publisher.join(timeout=2)
            self.assertFalse(publisher.is_alive())
            wire = socket.receive_json()

        self.assertEqual(wire["type"], "event")
        self.assertEqual(wire["data"], event_holder[0])

    def test_websocket_disconnect_drops_client_and_app_shutdown_unsubscribes(self) -> None:
        self.assertEqual(self.bus.subscriber_count, 1)
        self.assertEqual(self.app.state.agent_event_broker.client_count, 0)
        ticket = self._issue_ticket()
        with self.client.websocket_connect(
            f"{API_PREFIX}/events?ticket={ticket}"
        ) as socket:
            socket.receive_json()
            self.assertEqual(self.app.state.agent_event_broker.client_count, 1)
        self.assertEqual(self.app.state.agent_event_broker.client_count, 0)

        self._close_client()
        self.assertEqual(self.bus.subscriber_count, 0)

    def test_websocket_queue_overflow_requires_durable_http_resync(self) -> None:
        self._close_client()
        self._open_client(queue_size=1)
        ticket = self._issue_ticket()
        with self.client.websocket_connect(
            f"{API_PREFIX}/events?ticket={ticket}"
        ) as socket:
            socket.receive_json()

            def flood() -> None:
                for index in range(20):
                    self.bus.publish(
                        "agent.runtime.delta",
                        {
                            "sessionId": "session-active",
                            "turnId": "turn-active",
                            "text": str(index),
                        },
                        source="overflow-test",
                    )

            publisher = threading.Thread(target=flood)
            publisher.start()
            publisher.join(timeout=2)
            self.assertFalse(publisher.is_alive())
            # The sender may have already drained one event while the flood is
            # being scheduled. Inspect the bounded set of published messages
            # instead of assuming the overflow marker is always first.
            wire = None
            for _ in range(20):
                candidate = socket.receive_json()
                if candidate.get("type") == "resync_required":
                    wire = candidate
                    break

        self.assertIsNotNone(wire, "event flood did not request an HTTP resync")
        self.assertEqual(wire["type"], "resync_required")
        self.assertEqual(wire["data"]["reason"], "queue_overflow")

    def test_event_broker_bounds_cross_thread_ingress_before_the_asyncio_loop(self) -> None:
        class DeferredLoop:
            def __init__(self) -> None:
                self.callbacks: list[tuple] = []

            def is_closed(self) -> bool:
                return False

            def call_soon_threadsafe(self, callback, *args) -> None:
                self.callbacks.append((callback, args))

            def call_soon(self, callback, *args) -> None:
                self.callbacks.append((callback, args))

        bus = EventBus()
        loop = DeferredLoop()
        broker = AgentEventBroker(bus, queue_size=2)
        broker.start(loop)
        _, queue = broker.connect()
        for index in range(100):
            bus.publish(
                "agent.runtime.delta",
                {"sessionId": "session-active", "text": str(index)},
            )
        self.assertEqual(len(loop.callbacks), 1)
        callback, args = loop.callbacks.pop(0)
        callback(*args)
        wire = queue.get_nowait()
        self.assertEqual(wire["type"], "resync_required")
        self.assertEqual(wire["data"]["stage"], "broker_ingress")
        broker.stop()

    def test_responses_never_leak_tracebacks_tokens_provider_keys_or_file_content(self) -> None:
        self.sessions.details["session-idle"]["resources"].extend(
            [
                {
                    "id": "resource-signed",
                    "kind": "url",
                    "uri": "https://user:pass@example.com/file?X-Amz-Signature=secret#token",
                    "owner_session_id": "session-idle",
                    "metadata": {
                        "sha256": "abc123",
                        "content": "nested file contents must not cross the API",
                    },
                },
                {
                    "id": "resource-data",
                    "kind": "file",
                    "uri": "data:text/plain;base64,c2VjcmV0",
                    "owner_session_id": "session-idle",
                },
            ]
        )
        self.sessions.details["session-idle"]["messages"].append(
            {
                "id": "message-error",
                "version": 2,
                "role": "system",
                "kind": "error",
                "content": "runtime-secret-that-must-not-cross-the-api",
            }
        )
        targets = self.client.get(f"{API_PREFIX}/agent-targets", headers=self._auth())
        self.assertEqual(targets.status_code, 200, targets.text)
        self.assertNotIn(PROVIDER_SECRET, targets.text)
        self.assertNotIn("apiKey", targets.text)

        detail = self.client.get(
            f"{API_PREFIX}/sessions/session-idle",
            headers=self._auth(),
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertNotIn(PROVIDER_SECRET, detail.text)
        self.assertNotIn("arbitrary local file contents", detail.text)
        self.assertNotIn("nested file contents", detail.text)
        self.assertNotIn("runtime-secret-that-must-not-cross-the-api", detail.text)
        self.assertNotIn("X-Amz-Signature", detail.text)
        self.assertNotIn("user:pass", detail.text)
        resource = detail.json()["data"]["resources"][0]
        self.assertNotIn("content", resource)
        self.assertEqual(resource["uri"], "E:/private/context.md")
        resources = detail.json()["data"]["resources"]
        self.assertEqual(resources[1]["uri"], "https://example.com/file")
        self.assertEqual(resources[2]["uri"], "[embedded-resource-redacted]")

        self.host.start_error = RuntimeError(
            f"provider crashed with key={PROVIDER_SECRET} token={API_TOKEN}"
        )
        failure = self.client.post(
            f"{API_PREFIX}/sessions",
            json={
                "targetId": "target-1",
                "content": "Fail safely",
                "clientRequestId": "redaction-failure-1",
            },
            headers=self._auth(),
        )
        body = self._assert_error(failure, 500, "internal_error")
        serialized = json.dumps(body, ensure_ascii=False)
        for forbidden in (
            PROVIDER_SECRET,
            API_TOKEN,
            "RuntimeError",
            "traceback",
            "Traceback",
        ):
            self.assertNotIn(forbidden, serialized)

        ticket = self._issue_ticket()
        with self.client.websocket_connect(
            f"{API_PREFIX}/events?ticket={ticket}"
        ) as socket:
            socket.receive_json()
            self.bus.publish(
                "agent.runtime.error",
                {
                    "sessionId": "session-active",
                    "error": f"Authorization: Bearer {API_TOKEN} {PROVIDER_SECRET}",
                },
            )
            event = socket.receive_json()
        serialized_event = json.dumps(event, ensure_ascii=False)
        self.assertNotIn(API_TOKEN, serialized_event)
        self.assertNotIn(PROVIDER_SECRET, serialized_event)
        self.assertEqual(event["data"]["payload"]["errorCode"], "runtime_error")


if __name__ == "__main__":
    unittest.main()
