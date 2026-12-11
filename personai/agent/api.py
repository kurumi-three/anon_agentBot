"""Authenticated HTTP/WebSocket facade for the headless agent services.

This module deliberately contains no Qt objects. It is hosted in the desktop
process so cancellation and live EventBus events use the same AgentHost as the
pet workspace.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import secrets
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit, urlunsplit

from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from personai.agent import session_service as default_session_service
from personai.common import event_bus as default_event_bus
from personai.workspace import task_service as default_task_service
from personai.agent.host import get_agent_host
from personai.agent.runtime import (
    AgentTargetDisabled,
    AgentTargetNotFound,
    RuntimeAdapterNotFound,
    RuntimeBusyError,
    RuntimeLaunchError,
)

API_PREFIX = "/api/v1"
DEFAULT_MAX_REQUEST_BYTES = 64 * 1024
DEFAULT_WS_QUEUE_SIZE = 256
DEFAULT_WS_TICKET_TTL = 30.0
WS_HEARTBEAT_SECONDS = 20.0


def _upload_limit(method: str, path: str) -> tuple[int, bool] | None:
    """(byte limit, streamed) for authenticated routes that accept large bodies.

    Streamed endpoints write to disk and enforce the same limit while reading,
    so the guard checks Content-Length but does not buffer the body in memory.
    """
    if method != "POST":
        return None
    from personai.plugins import package_hooks
    limit = package_hooks.upload_limit(path)  # installed plugin packages (0014)
    if limit is not None:
        return limit
    if path == API_PREFIX + "/admin/restore/preview":
        from personai.backups.archive import MAX_UPLOAD
        return MAX_UPLOAD, True
    if path == API_PREFIX + "/admin/appearance/live2d/import":
        from personai.desktop.live2d_library import MAX_ARCHIVE_BYTES
        return MAX_ARCHIVE_BYTES, True
    if path == API_PREFIX + "/admin/skills/import":
        from personai.prompts.skill_loader import MAX_SKILL_ARCHIVE_BYTES
        return MAX_SKILL_ARCHIVE_BYTES, True
    if path == API_PREFIX + "/workbench/rpc":
        return 512 * 1024, False
    if path == API_PREFIX + "/workbench/upload-image":
        return 16 * 1024 * 1024, False
    return None

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_BEARER_VALUE_RE = re.compile(
    r"(?i)\bbearer\s+[A-Za-z0-9._~+\-/=]{8,}"
)
_CREDENTIAL_VALUE_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|authorization)"
    r"\s*[:=]\s*['\"]?[^\s,'\"}]{4,}"
)
_EVENT_TYPES = {
    "agent.runtime.started",
    "agent.runtime.delta",
    "agent.runtime.reasoning",
    "agent.runtime.interaction",
    "agent.runtime.error",
    "agent.runtime.finished",
    "agent.interaction.responded",
    "agent.message.created",
    "agent.session.created",
    "agent.session.policy_changed",
    "agent.session.deleted",
    "agent.session.cancel_requested",
    "agent.session.control_dispatched",
    "agent.session.control_ready",
    "agent.session.finished",
    "agent.session.status_changed",
    "agent.turn.started",
    "agent.turn.finished",
    "agent.turn.cancel_requested",
    "agent.handoff.created",
    "agent.handoff.updated",
    "agent.resource.shared",
    "agent.command.created",
    "agent.command.updated",
    "agent.tool.updated",
    "agent.tool.output",
    "agent.thought.updated",
    "agent.widget.updated",
    "agent.job.updated",
    "agent.artifact.updated",
    "discussion.instruction.requested",
    "discussion.instruction.applied",
    "discussion.pause.requested",
    "discussion.paused",
    "discussion.resume.requested",
    "discussion.resumed",
    "discussion.agent.retry_requested",
    "discussion.agent.retrying",
    "discussion.reconverge.requested",
    "discussion.reconverging",
    "task.created",
    "task.updated",
    "task.started",
    "task.completed",
    "task.failed",
    "task.stopped",
    "task.removed",
    "knowledge.updated",
    "admin.settings_changed",
    "companion.command",
    "service.health.changed",
}
_SENSITIVE_KEYS = {
    "apikey",
    "api_key",
    "authorization",
    "password",
    "secret",
    "token",
    "accesstoken",
    "access_token",
    "refreshtoken",
    "refresh_token",
    "providerconfig",
    "provider_config",
}
_RESOURCE_PAYLOAD_KEYS = {
    "base64",
    "blob",
    "body",
    "bytes",
    "content",
    "data",
    "excerpt",
    "filecontent",
    "file_content",
    "payload",
    "preview",
    "raw",
    "text",
}


@dataclass(frozen=True)
class AuthContext:
    device_id: str


class ApiProblem(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})


def _request_id(request: Request) -> str:
    value = str(getattr(request.state, "request_id", "") or "")
    return value or f"req-{uuid.uuid4().hex}"


def _known_redact_values(api_token: str) -> tuple[str, ...]:
    values = {str(api_token or "")}
    try:
        from personai.providers import model_config

        for provider in model_config.load_providers():
            values.add(str(getattr(provider, "api_key", "") or ""))
    except Exception:
        pass
    return tuple(value for value in values if len(value) >= 4)


def _sensitive_key(normalized: str, compact: str) -> bool:
    return bool(
        normalized in _SENSITIVE_KEYS
        or compact in _SENSITIVE_KEYS
        or normalized.endswith("_api_key")
        or compact.endswith("apikey")
        or normalized.endswith("_password")
        or normalized.endswith("_secret")
        or normalized.endswith("_access_token")
        or normalized.endswith("_refresh_token")
    )


def _redact_text(value: str, redact_values: tuple[str, ...]) -> str:
    text_value = str(value)
    for secret_value in redact_values:
        if secret_value:
            text_value = text_value.replace(secret_value, "[REDACTED]")
    text_value = _BEARER_VALUE_RE.sub("Bearer [REDACTED]", text_value)
    return _CREDENTIAL_VALUE_RE.sub(
        lambda match: f"{match.group(1)}=[REDACTED]",
        text_value,
    )


def _public_resource_uri(value: Any, redact_values: tuple[str, ...]) -> str:
    uri = _redact_text(str(value or ""), redact_values)
    lowered = uri.lstrip().lower()
    if (
        re.match(r"^[A-Za-z]:[\\/]", uri)
        or (uri.startswith("/") and not uri.startswith("//"))
        or uri.startswith(("./", "../", "\\\\"))
    ):
        return uri
    if lowered.startswith(("data:", "blob:", "javascript:", "vbscript:")):
        return "[embedded-resource-redacted]"
    scheme_relative = uri.startswith("//")
    try:
        parsed = urlsplit(f"https:{uri}" if scheme_relative else uri)
    except ValueError:
        return "[invalid-resource-uri]"
    if parsed.scheme.lower() in {"http", "https", "file"}:
        # Userinfo, query strings, and fragments frequently carry reusable
        # credentials (signed URLs included); clients only need display metadata.
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = parsed.port
        except ValueError:
            return "[invalid-resource-uri]"
        if port is not None:
            host = f"{host}:{port}"
        safe = urlunsplit((parsed.scheme.lower(), host, parsed.path, "", ""))
        return safe.removeprefix("https:") if scheme_relative else safe
    if not parsed.scheme:
        return uri
    return "[unsupported-resource-uri]"


def _public_resource_metadata(
    value: Any,
    redact_values: tuple[str, ...] = (),
) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            normalized = key.replace("-", "_").lower()
            compact = normalized.replace("_", "")
            if (
                _sensitive_key(normalized, compact)
                or normalized in _RESOURCE_PAYLOAD_KEYS
                or compact in _RESOURCE_PAYLOAD_KEYS
            ):
                continue
            result[key] = _public_resource_metadata(item, redact_values)
        return result
    if isinstance(value, (list, tuple)):
        return [_public_resource_metadata(item, redact_values) for item in value]
    if isinstance(value, str):
        return _redact_text(value, redact_values)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)


def _public(value: Any, redact_values: tuple[str, ...] = ()) -> Any:
    """Copy JSON-like data while removing credential-shaped fields."""
    if isinstance(value, dict):
        event_type = str(value.get("type") or "")
        if event_type == "agent.runtime.error" and isinstance(value.get("payload"), dict):
            safe_payload = dict(value["payload"])
            safe_payload.pop("error", None)
            safe_payload["errorCode"] = "runtime_error"
            value = {**value, "payload": safe_payload}
        elif event_type == "agent.runtime.finished" and isinstance(value.get("payload"), dict):
            safe_payload = dict(value["payload"])
            persistence_error = bool(safe_payload.pop("persistenceError", ""))
            safe_payload["persistenceError"] = persistence_error
            value = {**value, "payload": safe_payload}
        result: dict[str, Any] = {}
        is_resource = bool(
            "kind" in value
            and "uri" in value
            and (
                "owner_session_id" in value
                or "ownerSessionId" in value
                or str(value.get("id") or "").startswith(("agent-resource-", "resource-"))
            )
        )
        is_error_message = bool(
            str(value.get("kind") or "").lower() == "error"
            and "content" in value
        )
        is_handoff = bool(
            "source_session_id" in value
            and "target_id" in value
            and "instruction" in value
        )
        for raw_key, item in value.items():
            key = str(raw_key)
            normalized = key.replace("-", "_").lower()
            compact = normalized.replace("_", "")
            if _sensitive_key(normalized, compact):
                continue
            if is_resource and (
                normalized in _RESOURCE_PAYLOAD_KEYS
                or compact in _RESOURCE_PAYLOAD_KEYS
            ):
                # Shared resources expose metadata, never embedded file data.
                continue
            if is_resource and normalized == "uri":
                result[key] = _public_resource_uri(item, redact_values)
                continue
            if is_error_message and normalized == "content":
                result[key] = "Runtime failed; inspect desktop logs for details"
                continue
            if is_handoff and normalized == "error":
                result[key] = "runtime_error" if item else ""
                continue
            result[key] = (
                _public_resource_metadata(item, redact_values)
                if is_resource and normalized == "metadata"
                else _public(item, redact_values)
            )
        return result
    if isinstance(value, (list, tuple)):
        return [_public(item, redact_values) for item in value]
    if isinstance(value, str):
        return _redact_text(value, redact_values)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)


def _success(
    request: Request,
    data: Any,
    *,
    status_code: int = 200,
    headers: Optional[dict[str, str]] = None,
) -> JSONResponse:
    sanitizer = getattr(request.app.state, "agent_api_sanitizer", _public)
    response = JSONResponse(
        {"ok": True, "data": sanitizer(data), "requestId": _request_id(request)},
        status_code=status_code,
        headers=headers,
    )
    response.headers["X-Request-ID"] = _request_id(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _failure(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    details: Optional[dict[str, Any]] = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        sanitizer = getattr(request.app.state, "agent_api_sanitizer", _public)
        error["details"] = sanitizer(details)
    response = JSONResponse(
        {"ok": False, "error": error, "requestId": _request_id(request)},
        status_code=status_code,
    )
    response.headers["X-Request-ID"] = _request_id(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


class WsTicketStore:
    """Thread-safe, short-lived, single-consumption WebSocket tickets."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_WS_TICKET_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = max(1.0, float(ttl_seconds))
        self._clock = clock
        self._tickets: dict[str, tuple[str, float]] = {}
        self._lock = threading.RLock()

    @property
    def ttl_seconds(self) -> float:
        return self._ttl

    @property
    def count(self) -> int:
        with self._lock:
            self._prune_locked(self._clock())
            return len(self._tickets)

    def issue(self, device_id: str) -> dict[str, Any]:
        ticket = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            self._tickets[ticket] = (str(device_id), now + self._ttl)
        return {"ticket": ticket, "expiresIn": int(self._ttl)}

    def consume(self, ticket: str) -> Optional[str]:
        normalized = str(ticket or "").strip()
        if not normalized:
            return None
        now = self._clock()
        with self._lock:
            entry = self._tickets.pop(normalized, None)
            self._prune_locked(now)
        if entry is None or entry[1] <= now:
            return None
        return entry[0]

    def _prune_locked(self, now: float) -> None:
        expired = [key for key, (_, deadline) in self._tickets.items() if deadline <= now]
        for key in expired:
            self._tickets.pop(key, None)


@dataclass
class _BrokerClient:
    queue: asyncio.Queue
    resync_pending: bool = False


class AgentEventBroker:
    """Fan out process-local events to bounded asyncio client queues."""

    def __init__(
        self,
        event_source: Any,
        *,
        queue_size: int = DEFAULT_WS_QUEUE_SIZE,
        sanitizer: Callable[[Any], Any] = _public,
    ) -> None:
        self._event_source = event_source
        self._queue_size = max(1, int(queue_size))
        self._sanitizer = sanitizer
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._clients: dict[str, _BrokerClient] = {}
        self._ingress: deque[tuple[str, dict[str, Any]]] = deque()
        self._ingress_limit = self._queue_size
        self._drain_scheduled = False
        self._lock = threading.RLock()

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        with self._lock:
            if self._unsubscribe is not None:
                return
            self._loop = loop or asyncio.get_running_loop()
            self._unsubscribe = self._event_source.subscribe(
                self._on_event,
                event_types=set(_EVENT_TYPES),
            )

    def stop(self) -> None:
        with self._lock:
            unsubscribe = self._unsubscribe
            self._unsubscribe = None
            self._loop = None
            self._clients.clear()
            self._ingress.clear()
            self._drain_scheduled = False
        if unsubscribe is not None:
            unsubscribe()

    def connect(self) -> tuple[str, asyncio.Queue]:
        client_id = f"ws-{uuid.uuid4().hex}"
        client = _BrokerClient(asyncio.Queue(maxsize=self._queue_size))
        with self._lock:
            self._clients[client_id] = client
        return client_id, client.queue

    def disconnect(self, client_id: str) -> None:
        with self._lock:
            self._clients.pop(str(client_id), None)
            if not self._clients:
                self._ingress.clear()

    def consumed(self, client_id: str, item: dict[str, Any]) -> None:
        if item.get("type") != "resync_required":
            return
        with self._lock:
            client = self._clients.get(client_id)
            if client is not None:
                client.resync_pending = False

    def _on_event(self, event: dict[str, Any]) -> None:
        schedule_drain = False
        with self._lock:
            loop = self._loop
            if loop is None or loop.is_closed() or not self._clients:
                return
            normalized_event = dict(event)
            if len(self._ingress) >= self._ingress_limit:
                self._ingress.clear()
                self._ingress.append(
                    (
                        "resync",
                        {
                            "reason": "queue_overflow",
                            "stage": "broker_ingress",
                            "droppedEventType": str(event.get("type") or ""),
                        },
                    )
                )
            else:
                self._ingress.append(("event", normalized_event))
            if not self._drain_scheduled:
                self._drain_scheduled = True
                schedule_drain = True
        if not schedule_drain:
            return
        try:
            loop.call_soon_threadsafe(self._drain_ingress)
        except RuntimeError:
            with self._lock:
                self._drain_scheduled = False
                self._ingress.clear()

    def _drain_ingress(self) -> None:
        with self._lock:
            if not self._ingress:
                self._drain_scheduled = False
                return
            entries = list(self._ingress)
            self._ingress.clear()
        for entry_type, payload in entries:
            if entry_type == "resync":
                self._broadcast_resync(payload)
            else:
                self._broadcast(payload)
        # Yield after one bounded batch so the WebSocket sender and heartbeat
        # coroutines cannot be starved by a continuously producing runtime.
        with self._lock:
            loop = self._loop
            has_more = bool(self._ingress)
            if not has_more:
                self._drain_scheduled = False
        if has_more and loop is not None and not loop.is_closed():
            loop.call_soon(self._drain_ingress)

    def _broadcast_resync(self, data: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            if client.resync_pending:
                continue
            while True:
                try:
                    client.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            client.resync_pending = True
            client.queue.put_nowait(
                {"type": "resync_required", "data": self._sanitizer(data)}
            )

    def _broadcast(self, event: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._clients.values())
        item = {"type": "event", "data": self._sanitizer(event)}
        for client in clients:
            if client.resync_pending:
                continue
            try:
                client.queue.put_nowait(item)
                continue
            except asyncio.QueueFull:
                pass
            while True:
                try:
                    client.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            client.resync_pending = True
            client.queue.put_nowait(
                {
                    "type": "resync_required",
                    "data": {
                        "reason": "queue_overflow",
                        "droppedEventType": str(event.get("type") or ""),
                    },
                }
            )


def _default_command_store() -> Any:
    from personai.agent import api_commands as agent_api_commands

    factory = getattr(agent_api_commands, "get_agent_api_command_store", None)
    return factory() if callable(factory) else agent_api_commands


def _canonical_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _integer(
    value: Any,
    name: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ApiProblem(422, "invalid_parameter", f"{name} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise ApiProblem(
            422,
            "invalid_parameter",
            f"{name} must be between {minimum} and {maximum}",
        )
    return parsed


def _number(
    value: Any,
    name: str,
    *,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    if value is None or value == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ApiProblem(422, "invalid_parameter", f"{name} must be a number") from exc
    if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
        raise ApiProblem(
            422,
            "invalid_parameter",
            f"{name} must be between {minimum:g} and {maximum:g}",
        )
    return parsed


def _boolean(value: Any, name: str, *, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ApiProblem(422, "invalid_parameter", f"{name} must be a boolean")


def _text(
    body: dict[str, Any],
    name: str,
    *,
    required: bool = False,
    maximum: int,
) -> str:
    raw = body.get(name)
    if raw is None:
        value = ""
    elif isinstance(raw, str):
        value = raw.strip()
    else:
        raise ApiProblem(422, "invalid_parameter", f"{name} must be a string")
    if required and not value:
        code = "input_empty" if name in {"content", "title"} else "invalid_parameter"
        raise ApiProblem(422, code, f"{name} must not be empty")
    if len(value) > maximum:
        raise ApiProblem(
            422,
            "input_too_long",
            f"{name} must not exceed {maximum} characters",
        )
    return value


async def _json_object(request: Request) -> dict[str, Any]:
    content_type = str(request.headers.get("content-type") or "").lower()
    if content_type and "application/json" not in content_type:
        raise ApiProblem(415, "unsupported_media_type", "Content-Type must be application/json")
    try:
        value = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise ApiProblem(400, "invalid_json", "Request body must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ApiProblem(422, "invalid_body", "Request body must be a JSON object")
    return value


def _claim_command(
    store: Any,
    *,
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
) -> dict[str, Any]:
    return dict(store.claim(device_id, key, operation, request_hash))


def _complete_command(
    store: Any,
    *,
    device_id: str,
    key: str,
    operation: str,
    request_hash: str,
    status_code: int,
    data: Any,
) -> None:
    store.complete(
        device_id,
        key,
        operation,
        request_hash,
        status_code,
        data,
    )


def _claim_outcome(request: Request, claim: dict[str, Any]) -> Optional[JSONResponse]:
    result = str(claim.get("result") or claim.get("kind") or "")
    if result in {"acquired", "owner"}:
        return None
    if result == "conflict":
        raise ApiProblem(
            409,
            "idempotency_conflict",
            "clientRequestId was already used for a different request",
        )
    if result in {"in_progress", "in-progress"}:
        raise ApiProblem(
            409,
            "idempotency_in_progress",
            "This request may still be processing or its outcome may be unknown; "
            "inspect sessions or tasks before submitting any new request",
        )
    if result == "replay":
        status_code = int(claim.get("status_code") or 200)
        stored = claim.get("data")
        headers = {"Idempotency-Replayed": "true"}
        if isinstance(stored, dict) and stored.get("ok") is False:
            error = stored.get("error") if isinstance(stored.get("error"), dict) else {}
            response = _failure(
                request,
                status_code,
                str(error.get("code") or "request_failed"),
                str(error.get("message") or "The original request failed"),
                details=error.get("details") if isinstance(error.get("details"), dict) else None,
            )
            response.headers.update(headers)
            return response
        data = stored.get("data") if isinstance(stored, dict) and "data" in stored else stored
        return _success(request, data, status_code=status_code, headers=headers)
    raise ApiProblem(500, "idempotency_error", "The command receipt is invalid")


def _problem_for_runtime(exc: Exception) -> ApiProblem:
    if isinstance(exc, RuntimeBusyError):
        return ApiProblem(409, "session_busy", "The session already has an active runtime")
    if isinstance(exc, AgentTargetNotFound):
        return ApiProblem(404, "target_not_found", "The requested agent target was not found")
    if isinstance(exc, AgentTargetDisabled):
        return ApiProblem(409, "target_disabled", "The requested agent target is disabled")
    if isinstance(exc, RuntimeAdapterNotFound):
        return ApiProblem(503, "runtime_unavailable", "The requested runtime is unavailable")
    if isinstance(exc, RuntimeLaunchError):
        return ApiProblem(502, "runtime_launch_failed", "The agent runtime could not be started")
    if isinstance(exc, ValueError):
        return ApiProblem(422, "invalid_request", str(exc) or "The request is invalid")
    return ApiProblem(500, "internal_error", "An internal error occurred")


def _stored_problem(problem: ApiProblem) -> dict[str, Any]:
    error: dict[str, Any] = {"code": problem.code, "message": problem.message}
    if problem.details:
        error["details"] = _public(problem.details)
    return {"ok": False, "error": error}


def create_agent_api_app(
    *,
    api_token: str,
    host: Any = None,
    session_service: Any = None,
    task_service: Any = None,
    event_source: Any = None,
    event_bus: Any = None,
    command_store: Any = None,
    ticket_store: Optional[WsTicketStore] = None,
    ws_queue_size: int = DEFAULT_WS_QUEUE_SIZE,
    queue_size: Optional[int] = None,
    ws_ticket_ttl: float = DEFAULT_WS_TICKET_TTL,
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
    clock: Callable[[], float] = time.monotonic,
    enable_docs: bool = False,
    admin_ui_dir: Any = None,
) -> FastAPI:
    """Build the API app with injectable headless dependencies for tests."""
    expected_token = str(api_token or "")
    if len(expected_token) < 32:
        raise ValueError("api_token must contain at least 32 characters")
    agent_host = host or get_agent_host()
    sessions = session_service or default_session_service
    tasks = task_service or default_task_service
    events = event_source or event_bus or default_event_bus
    commands = command_store or _default_command_store()
    tickets = ticket_store or WsTicketStore(ttl_seconds=ws_ticket_ttl, clock=clock)
    resolved_queue_size = ws_queue_size if queue_size is None else queue_size
    request_limit = max(1024, int(max_request_bytes))
    token_fingerprint = hashlib.sha256(expected_token.encode("utf-8")).hexdigest()
    device_id = f"device-{token_fingerprint[:20]}"
    expected_token_bytes = expected_token.encode("utf-8")
    redact_values = _known_redact_values(expected_token)
    sanitizer = lambda value: _public(value, redact_values)
    broker = AgentEventBroker(
        events,
        queue_size=resolved_queue_size,
        sanitizer=sanitizer,
    )

    def authorization_problem(authorization: str) -> Optional[ApiProblem]:
        if not authorization:
            return ApiProblem(
                401,
                "authentication_required",
                "A Bearer token is required",
            )
        scheme, separator, supplied = authorization.partition(" ")
        valid = False
        if separator and scheme.lower() == "bearer" and supplied:
            valid = secrets.compare_digest(
                supplied.encode("utf-8"),
                expected_token_bytes,
            )
        if not valid:
            return ApiProblem(401, "invalid_token", "The Bearer token is invalid")
        return None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        broker.start(asyncio.get_running_loop())
        try:
            yield
        finally:
            broker.stop()

    docs_url = "/docs" if enable_docs else None
    openapi_url = "/openapi.json" if enable_docs else None
    app = FastAPI(
        title="PersonAI Agent API",
        version="1",
        docs_url=docs_url,
        redoc_url=None,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )
    app.state.agent_event_broker = broker
    app.state.ws_ticket_store = tickets
    app.state.agent_api_command_store = commands
    app.state.agent_api_sanitizer = sanitizer

    @app.middleware("http")
    async def request_guard(request: Request, call_next: Callable[..., Any]):
        supplied_id = str(request.headers.get("x-request-id") or "").strip()
        request.state.request_id = (
            supplied_id
            if _REQUEST_ID_RE.fullmatch(supplied_id)
            else f"req-{uuid.uuid4().hex}"
        )
        is_public_health = request.url.path == f"{API_PREFIX}/health"
        if request.url.path.startswith(API_PREFIX) and not is_public_health:
            auth_problem = authorization_problem(
                str(request.headers.get("authorization") or "")
            )
            if auth_problem is not None:
                response = _failure(
                    request,
                    auth_problem.status_code,
                    auth_problem.code,
                    auth_problem.message,
                )
                response.headers["WWW-Authenticate"] = "Bearer"
                response.headers["Connection"] = "close"
                return response
        upload = _upload_limit(request.method, request.url.path)
        body_limit, streamed = upload if upload else (request_limit, False)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                too_large = int(content_length) > body_limit
            except ValueError:
                too_large = False
            if too_large:
                response = _failure(
                    request,
                    413,
                    "request_too_large",
                    f"Request body must not exceed {body_limit} bytes",
                )
                response.headers["X-Request-ID"] = _request_id(request)
                response.headers["Connection"] = "close"
                return response
        if streamed:
            # Authentication already passed; the endpoint streams the body to disk.
            response = await call_next(request)
            response.headers["X-Request-ID"] = _request_id(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        chunks: list[bytes] = []
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > body_limit:
                response = _failure(
                    request,
                    413,
                    "request_too_large",
                    f"Request body must not exceed {body_limit} bytes",
                )
                response.headers["Connection"] = "close"
                return response
            chunks.append(chunk)
        # Starlette's wrapped receive replays this bounded cache to the
        # endpoint, so JSON parsing never reads the network body twice.
        request._body = b"".join(chunks)
        response = await call_next(request)
        response.headers["X-Request-ID"] = _request_id(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(ApiProblem)
    async def api_problem_handler(request: Request, exc: ApiProblem):
        return _failure(
            request,
            exc.status_code,
            exc.code,
            exc.message,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, _: RequestValidationError):
        return _failure(request, 422, "invalid_request", "The request is invalid")

    @app.exception_handler(Exception)
    async def internal_error_handler(request: Request, _: Exception):
        return _failure(request, 500, "internal_error", "An internal error occurred")

    async def require_auth(request: Request) -> AuthContext:
        authorization = str(request.headers.get("authorization") or "")
        problem = authorization_problem(authorization)
        if problem is not None:
            raise problem
        return AuthContext(device_id=device_id)

    @app.get(f"{API_PREFIX}/health")
    async def health(request: Request):
        return _success(request, {"status": "ok", "apiVersion": "v1"})

    @app.get(f"{API_PREFIX}/me")
    async def me(request: Request, auth: AuthContext = Depends(require_auth)):
        return _success(
            request,
            {
                "deviceId": auth.device_id,
                "apiVersion": "v1",
                "capabilities": [
                    "sessions.read",
                    "sessions.create",
                    "sessions.input",
                    "sessions.cancel",
                    "tasks.read",
                    "tasks.create",
                    "events.read",
                ],
            },
        )

    @app.post(f"{API_PREFIX}/auth/ws-ticket")
    async def issue_ws_ticket(
        request: Request,
        auth: AuthContext = Depends(require_auth),
    ):
        return _success(request, tickets.issue(auth.device_id), status_code=201)

    @app.get(f"{API_PREFIX}/agent-targets")
    async def list_agent_targets(
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        targets_payload = await run_in_threadpool(agent_host.list_agent_targets)
        return _success(request, {"targets": targets_payload})

    @app.get(f"{API_PREFIX}/sessions")
    async def list_sessions(
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        query = request.query_params
        cards = await run_in_threadpool(
            sessions.list_session_cards,
            status=str(query.get("status") or "").strip() or None,
            kind=str(query.get("kind") or "").strip() or None,
            include_children=_boolean(
                query.get("includeChildren"),
                "includeChildren",
                default=False,
            ),
            limit=_integer(
                query.get("limit"),
                "limit",
                default=50,
                minimum=1,
                maximum=500,
            ),
        )
        return _success(request, {"sessions": cards})

    @app.get(f"{API_PREFIX}/sessions/overview")
    async def session_overview(
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        recent_limit = _integer(
            request.query_params.get("recentLimit"),
            "recentLimit",
            default=20,
            minimum=1,
            maximum=500,
        )
        snapshot = await run_in_threadpool(
            sessions.session_snapshot,
            recent_limit=recent_limit,
        )
        return _success(request, snapshot)

    @app.get(f"{API_PREFIX}/sessions/{{session_id}}")
    async def session_detail(
        session_id: str,
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        query = request.query_params
        detail = await run_in_threadpool(
            sessions.get_session_detail,
            session_id,
            after_version=_integer(
                query.get("afterVersion"),
                "afterVersion",
                default=0,
                minimum=0,
                maximum=2_147_483_647,
            ),
            message_limit=_integer(
                query.get("messageLimit"),
                "messageLimit",
                default=100,
                minimum=1,
                maximum=500,
            ),
            turn_limit=_integer(
                query.get("turnLimit"),
                "turnLimit",
                default=100,
                minimum=1,
                maximum=500,
            ),
        )
        if detail is None:
            raise ApiProblem(404, "session_not_found", "The session was not found")
        return _success(request, detail)

    @app.get(f"{API_PREFIX}/sessions/{{session_id}}/turns/{{turn_id}}/trace")
    async def turn_trace(session_id: str, turn_id: str, request: Request,
                         _: AuthContext = Depends(require_auth)):
        query = request.query_params
        trace = await run_in_threadpool(
            sessions.get_turn_trace, session_id, turn_id,
            after=_integer(query.get('after'), 'after', default=0, minimum=0, maximum=2_147_483_647),
            limit=_integer(query.get('limit'), 'limit', default=100, minimum=1, maximum=200),
        )
        if trace is None:
            raise ApiProblem(404, 'turn_not_found', 'The turn was not found in this session')
        return _success(request, trace)

    @app.get(f"{API_PREFIX}/sessions/{{session_id}}/turns/{{turn_id}}/diagnostics")
    async def turn_diagnostics(session_id: str, turn_id: str, request: Request,
                               _: AuthContext = Depends(require_auth)):
        from personai.agent.diagnostics import turn_diagnostics as report
        data = await run_in_threadpool(report, session_id, turn_id)
        if data is None:
            raise ApiProblem(404, 'turn_not_found', 'The turn was not found in this session')
        return _success(request, data)

    @app.get(f"{API_PREFIX}/sessions/{{session_id}}/updates")
    async def session_updates(
        session_id: str,
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        query = request.query_params
        updates = await run_in_threadpool(
            sessions.get_session_updates,
            session_id,
            after_version=_integer(
                query.get("afterVersion"),
                "afterVersion",
                default=0,
                minimum=0,
                maximum=2_147_483_647,
            ),
            limit=_integer(
                query.get("limit"),
                "limit",
                default=100,
                minimum=1,
                maximum=500,
            ),
        )
        if updates is None:
            raise ApiProblem(404, "session_not_found", "The session was not found")
        return _success(request, updates)

    @app.post(f"{API_PREFIX}/sessions")
    async def create_session(
        request: Request,
        auth: AuthContext = Depends(require_auth),
    ):
        body = await _json_object(request)
        target_id = _text(body, "targetId", required=True, maximum=256)
        content = _text(body, "content", required=True, maximum=32_768)
        title = _text(body, "title", maximum=200)
        system_prompt = _text(body, "systemPrompt", maximum=16_384)
        workspace_id = _text(body, "workspaceId", maximum=512)
        client_request_id = _text(
            body,
            "clientRequestId",
            required=True,
            maximum=128,
        )
        mode = _text(body, "mode", maximum=64) or "default"
        max_tokens_value = body.get("maxTokens")
        max_tokens = (
            _integer(
                max_tokens_value,
                "maxTokens",
                default=1,
                minimum=1,
                maximum=200_000,
            )
            if max_tokens_value is not None and max_tokens_value != ""
            else None
        )
        timeout = _number(
            body.get("timeout"),
            "timeout",
            default=60.0,
            minimum=1.0,
            maximum=300.0,
        )
        operation = "sessions.create"
        request_hash = _canonical_hash(body)
        claim = await run_in_threadpool(
            _claim_command,
            commands,
            device_id=auth.device_id,
            key=client_request_id,
            operation=operation,
            request_hash=request_hash,
        )
        replay = _claim_outcome(request, claim)
        if replay is not None:
            return replay
        try:
            execution = await run_in_threadpool(
                agent_host.start_agent,
                target_id,
                content=content,
                system_prompt=system_prompt,
                title=title,
                workspace_id=workspace_id,
                kind="agent",
                client_submit_id=client_request_id,
                mode=mode,
                max_tokens=max_tokens,
                timeout=timeout,
            )
        except (
            RuntimeBusyError,
            AgentTargetNotFound,
            AgentTargetDisabled,
            RuntimeAdapterNotFound,
            RuntimeLaunchError,
            ValueError,
        ) as exc:
            problem = _problem_for_runtime(exc)
            stored = _stored_problem(problem)
            await run_in_threadpool(
                _complete_command,
                commands,
                device_id=auth.device_id,
                key=client_request_id,
                operation=operation,
                request_hash=request_hash,
                status_code=problem.status_code,
                data=stored,
            )
            return _failure(
                request,
                problem.status_code,
                problem.code,
                problem.message,
                details=problem.details,
            )
        except Exception:
            problem = ApiProblem(500, "internal_error", "An internal error occurred")
            await run_in_threadpool(
                _complete_command,
                commands,
                device_id=auth.device_id,
                key=client_request_id,
                operation=operation,
                request_hash=request_hash,
                status_code=problem.status_code,
                data=_stored_problem(problem),
            )
            return _failure(
                request,
                problem.status_code,
                problem.code,
                problem.message,
            )
        stored = {"ok": True, "data": sanitizer(execution)}
        await run_in_threadpool(
            _complete_command,
            commands,
            device_id=auth.device_id,
            key=client_request_id,
            operation=operation,
            request_hash=request_hash,
            status_code=202,
            data=stored,
        )
        return _success(request, execution, status_code=202)

    @app.post(f"{API_PREFIX}/sessions/{{session_id}}/inputs")
    async def send_session_input(
        session_id: str,
        request: Request,
        auth: AuthContext = Depends(require_auth),
    ):
        body = await _json_object(request)
        content = _text(body, "content", required=True, maximum=32_768)
        client_submit_id = _text(
            body,
            "clientSubmitId",
            required=True,
            maximum=128,
        )
        session = await run_in_threadpool(agent_host.get_session, session_id)
        if session is None:
            raise ApiProblem(404, "session_not_found", "The session was not found")
        if not str(session.get("agent_target_id") or "").strip():
            raise ApiProblem(
                422,
                "unsupported_session_type",
                "Only a session with one durable agent target accepts a next turn",
            )
        mode = _text(body, "mode", maximum=64) or "default"
        max_tokens_value = body.get("maxTokens")
        max_tokens = (
            _integer(
                max_tokens_value,
                "maxTokens",
                default=1,
                minimum=1,
                maximum=200_000,
            )
            if max_tokens_value is not None and max_tokens_value != ""
            else None
        )
        timeout = _number(
            body.get("timeout"),
            "timeout",
            default=60.0,
            minimum=1.0,
            maximum=300.0,
        )
        operation = f"sessions.input:{session_id}"
        request_hash = _canonical_hash(body)
        claim = await run_in_threadpool(
            _claim_command,
            commands,
            device_id=auth.device_id,
            key=client_submit_id,
            operation=operation,
            request_hash=request_hash,
        )
        claim_result = str(claim.get("result") or claim.get("kind") or "")
        # An input has a second durable idempotency boundary in AgentHost:
        # (session_id, clientSubmitId). Therefore an ambiguous API receipt can
        # safely call send_input again and recover the existing Turn.
        if claim_result not in {"in_progress", "in-progress"}:
            replay = _claim_outcome(request, claim)
            if replay is not None:
                return replay
        try:
            execution = await run_in_threadpool(
                agent_host.send_input,
                session_id,
                content,
                client_submit_id=client_submit_id,
                mode=mode,
                max_tokens=max_tokens,
                timeout=timeout,
            )
        except RuntimeBusyError as exc:
            # RuntimeBusyError is raised before AgentHost creates a Turn, so
            # this transient failure is the one safe place to release a claim.
            await run_in_threadpool(
                commands.abandon,
                auth.device_id,
                client_submit_id,
                operation,
                request_hash,
            )
            raise _problem_for_runtime(exc) from exc
        except (
            AgentTargetNotFound,
            AgentTargetDisabled,
            RuntimeAdapterNotFound,
            RuntimeLaunchError,
            ValueError,
        ) as exc:
            problem = _problem_for_runtime(exc)
            await run_in_threadpool(
                _complete_command,
                commands,
                device_id=auth.device_id,
                key=client_submit_id,
                operation=operation,
                request_hash=request_hash,
                status_code=problem.status_code,
                data=_stored_problem(problem),
            )
            return _failure(
                request,
                problem.status_code,
                problem.code,
                problem.message,
                details=problem.details,
            )
        except Exception:
            problem = ApiProblem(500, "internal_error", "An internal error occurred")
            await run_in_threadpool(
                _complete_command,
                commands,
                device_id=auth.device_id,
                key=client_submit_id,
                operation=operation,
                request_hash=request_hash,
                status_code=problem.status_code,
                data=_stored_problem(problem),
            )
            return _failure(
                request,
                problem.status_code,
                problem.code,
                problem.message,
            )
        stored = {"ok": True, "data": sanitizer(execution)}
        await run_in_threadpool(
            _complete_command,
            commands,
            device_id=auth.device_id,
            key=client_submit_id,
            operation=operation,
            request_hash=request_hash,
            status_code=202,
            data=stored,
        )
        return _success(request, execution, status_code=202)

    @app.post(f"{API_PREFIX}/sessions/{{session_id}}/cancel")
    async def cancel_session(
        session_id: str,
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        result = await run_in_threadpool(agent_host.cancel_session, session_id)
        if bool(result.get("ok")):
            return _success(request, result, status_code=202)
        reason = str(result.get("reason") or "")
        mapping = {
            "not_found": (404, "session_not_found", "The session was not found"),
            "not_running": (409, "session_not_running", "The session is not running"),
            "controller_unavailable": (
                409,
                "controller_unavailable",
                "The live session controller is unavailable",
            ),
            "cancel_failed": (500, "cancel_failed", "The session could not be cancelled"),
        }
        status_code, code, message = mapping.get(
            reason,
            (500, "cancel_failed", "The session could not be cancelled"),
        )
        raise ApiProblem(status_code, code, message)

    @app.get(f"{API_PREFIX}/tasks")
    async def list_tasks(
        request: Request,
        _: AuthContext = Depends(require_auth),
    ):
        if callable(getattr(tasks, "task_snapshot", None)):
            snapshot = await run_in_threadpool(tasks.task_snapshot)
        else:
            snapshot = {"tasks": await run_in_threadpool(tasks.list_tasks)}
        return _success(request, snapshot)

    @app.post(f"{API_PREFIX}/tasks")
    async def create_task(
        request: Request,
        auth: AuthContext = Depends(require_auth),
    ):
        body = await _json_object(request)
        title = _text(body, "title", required=True, maximum=200)
        if "description" in body:
            description = _text(body, "description", maximum=16_384)
        else:
            description = _text(body, "desc", maximum=16_384)
        client_request_id = _text(
            body,
            "clientRequestId",
            required=True,
            maximum=128,
        )
        operation = "tasks.create"
        request_hash = _canonical_hash(body)
        claim = await run_in_threadpool(
            _claim_command,
            commands,
            device_id=auth.device_id,
            key=client_request_id,
            operation=operation,
            request_hash=request_hash,
        )
        replay = _claim_outcome(request, claim)
        if replay is not None:
            return replay
        try:
            task = await run_in_threadpool(
                tasks.create_task,
                title,
                description,
                source="agent_api",
            )
        except Exception:
            problem = ApiProblem(500, "internal_error", "An internal error occurred")
            await run_in_threadpool(
                _complete_command,
                commands,
                device_id=auth.device_id,
                key=client_request_id,
                operation=operation,
                request_hash=request_hash,
                status_code=problem.status_code,
                data=_stored_problem(problem),
            )
            return _failure(
                request,
                problem.status_code,
                problem.code,
                problem.message,
            )
        stored = {"ok": True, "data": sanitizer(task)}
        await run_in_threadpool(
            _complete_command,
            commands,
            device_id=auth.device_id,
            key=client_request_id,
            operation=operation,
            request_hash=request_hash,
            status_code=201,
            data=stored,
        )
        return _success(request, task, status_code=201)

    @app.websocket(f"{API_PREFIX}/events")
    async def websocket_events(websocket: WebSocket):
        ticket = str(websocket.query_params.get("ticket") or "")
        ticket_device_id = tickets.consume(ticket)
        if ticket_device_id is None:
            await websocket.close(code=4401, reason="invalid_ticket")
            return
        client_id, queue = broker.connect()
        receive_wait: Optional[asyncio.Task] = None
        event_wait: Optional[asyncio.Task] = None
        try:
            await websocket.accept()
            await websocket.send_json(
                {
                    "type": "hello",
                    "data": {
                        "protocolVersion": 1,
                        "apiVersion": "v1",
                        "deviceId": ticket_device_id,
                        "heartbeatSeconds": int(WS_HEARTBEAT_SECONDS),
                        "recovery": "session_detail_and_versioned_updates",
                    },
                }
            )
            receive_wait = asyncio.create_task(websocket.receive())
            event_wait = asyncio.create_task(queue.get())
            while True:
                done, _ = await asyncio.wait(
                    {receive_wait, event_wait},
                    timeout=WS_HEARTBEAT_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    await websocket.send_json(
                        {"type": "heartbeat", "timestamp": time.time()}
                    )
                    continue
                if receive_wait in done:
                    message = receive_wait.result()
                    if message.get("type") == "websocket.disconnect":
                        break
                    binary_message = message.get("bytes")
                    text_message = message.get("text")
                    incoming_size = (
                        len(binary_message)
                        if isinstance(binary_message, bytes)
                        else len(str(text_message or "").encode("utf-8"))
                    )
                    if incoming_size > request_limit:
                        await websocket.close(code=1009, reason="message_too_large")
                        break
                    if text_message:
                        try:
                            incoming = json.loads(text_message)
                        except (TypeError, json.JSONDecodeError):
                            incoming = None
                        if isinstance(incoming, dict) and incoming.get("type") == "ping":
                            await websocket.send_json(
                                {"type": "pong", "timestamp": time.time()}
                            )
                    receive_wait = asyncio.create_task(websocket.receive())
                if event_wait in done:
                    item = event_wait.result()
                    broker.consumed(client_id, item)
                    await websocket.send_json(item)
                    event_wait = asyncio.create_task(queue.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for pending in (receive_wait, event_wait):
                if pending is not None and not pending.done():
                    pending.cancel()
            broker.disconnect(client_id)

    from personai.admin.api import register_admin_routes
    from personai.admin.static import register_admin_static

    # Management can change provider credentials without restarting the API.
    def admin_sanitizer(value):
        return _public(value, _known_redact_values(expected_token))

    def admin_success(request, data):
        return _success(request, admin_sanitizer(data))

    register_admin_routes(
        app,
        require_auth=require_auth,
        success=admin_success,
        sanitizer=admin_sanitizer,
        tasks=tasks,
        host=agent_host,
        redact_values_fn=lambda: _known_redact_values(expected_token),
    )
    register_admin_static(app, ui_dir=admin_ui_dir)
    return app


create_app = create_agent_api_app
