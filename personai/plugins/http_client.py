"""Remote MCP HTTP client supporting Streamable HTTP and Legacy HTTP+SSE.

Security invariants:
- Only HTTPS endpoints (plus explicit loopback HTTP for local development).
- No cross-origin redirects and strict same-origin validation on SSE endpoints.
- Bounded response sizes, explicit deadlines, and cooperative cancellation.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from personai.common.http_tls import verified_ssl_context

from .package import EVENT_CAPABILITY, LOCAL_HTTP_HOSTS, PluginError, validate_http_url
from .stdio import MAX_MESSAGE_BYTES, PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


def _iter_sse_events(lines):
    """Yield (event_name, data_text) pairs from an SSE line stream."""
    event_name = "message"
    data_lines: list[str] = []
    data_bytes = 0
    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
                event_name = "message"
                data_lines = []
                data_bytes = 0
            continue
        if line.startswith(":"):
            continue
        if ":" in line:
            field, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""
        if field == "event":
            event_name = value.strip() or "message"
        elif field == "data":
            data_bytes += len(value.encode("utf-8"))
            if data_bytes > MAX_MESSAGE_BYTES:
                raise PluginError("远程 MCP SSE 响应超过大小限制。")
            data_lines.append(value)
    if data_lines:
        yield event_name, "\n".join(data_lines)


def _parse_rpc_message(raw_text: str, request_id: int) -> dict[str, Any] | None:
    try:
        message = json.loads(raw_text)
    except ValueError as exc:
        raise PluginError("远程 MCP 返回了无效的 JSON-RPC 消息。") from exc
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise PluginError("远程 MCP 返回了无效的协议消息。")
    if "method" in message and "id" not in message:
        return None
    if message.get("id") != request_id:
        return None
    if "error" in message:
        raise PluginError("远程 MCP 返回错误；未自动重试。")
    result = message.get("result")
    if not isinstance(result, dict):
        raise PluginError("远程 MCP 返回了无效的结果对象。")
    return result


class _StreamableHttpRPC:
    """MCP Streamable HTTP transport (JSON or SSE response per POST)."""

    def __init__(self, client: httpx.Client, url: str, headers: dict[str, str],
                 deadline: float, cancelled: Callable[[], bool]):
        self._client = client
        self._url = url
        self._base_headers = dict(headers)
        self._deadline = deadline
        self._cancelled = cancelled
        self._counter = 0
        self.session_id: str | None = None

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise PluginError("远程 MCP 响应超时，不会自动重试。")
        return remaining

    def _headers(self) -> dict[str, str]:
        merged = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **self._base_headers,
        }
        if self.session_id:
            merged["Mcp-Session-Id"] = self.session_id
        return merged

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._cancelled():
            raise PluginError("插件操作已取消。")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(body) > MAX_MESSAGE_BYTES:
            raise PluginError("插件请求超过大小限制。")
        try:
            with self._client.stream(
                "POST", self._url,
                content=body,
                headers=self._headers(),
                timeout=self._remaining(),
            ) as response:
                if response.status_code >= 400:
                    raise PluginError(f"远程 MCP 拒绝通知（HTTP {response.status_code}）。")
        except httpx.TimeoutException as exc:
            raise PluginError("远程 MCP 响应超时，不会自动重试。") from exc
        except httpx.HTTPError as exc:
            raise PluginError(f"远程 MCP 通信失败（{type(exc).__name__}）。") from exc

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._cancelled():
            raise PluginError("插件操作已取消。")
        self._counter += 1
        request_id = self._counter
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(body) > MAX_MESSAGE_BYTES:
            raise PluginError("插件请求超过大小限制。")
        try:
            with self._client.stream(
                "POST",
                self._url,
                content=body,
                headers=self._headers(),
                timeout=self._remaining(),
            ) as response:
                if response.status_code >= 400:
                    raise PluginError(f"远程 MCP 请求失败（HTTP {response.status_code}）。")
                session_header = response.headers.get("mcp-session-id")
                if session_header and not self.session_id:
                    self.session_id = session_header.strip()
                content_type = (response.headers.get("content-type") or "").lower()
                if "text/event-stream" in content_type:
                    for _event, data in _iter_sse_events(response.iter_lines()):
                        if self._cancelled():
                            raise PluginError("插件操作已取消。")
                        if time.monotonic() > self._deadline:
                            raise PluginError("远程 MCP 响应超时，不会自动重试。")
                        parsed = _parse_rpc_message(data, request_id)
                        if parsed is not None:
                            return parsed
                    raise PluginError("远程 MCP SSE 流结束前未收到匹配响应。")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if self._cancelled():
                        raise PluginError("插件操作已取消。")
                    self._remaining()
                    total += len(chunk)
                    if total > MAX_MESSAGE_BYTES:
                        raise PluginError("远程 MCP 响应超过大小限制。")
                    chunks.append(chunk)
                raw = b"".join(chunks).decode("utf-8")
                parsed = _parse_rpc_message(raw, request_id)
                if parsed is None:
                    raise PluginError("远程 MCP 响应 ID 不匹配。")
                return parsed
        except PluginError:
            raise
        except httpx.TimeoutException as exc:
            raise PluginError("远程 MCP 响应超时，不会自动重试。") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise PluginError(f"远程 MCP 通信失败（{type(exc).__name__}）。") from exc

    def close_session(self) -> None:
        if not self.session_id:
            return
        try:
            with self._client.stream("DELETE", self._url, headers=self._headers(), timeout=2.0):
                pass
        except Exception:  # noqa: BLE001 — best-effort remote session cleanup
            pass


class _LegacySseRPC:
    """Legacy MCP HTTP+SSE transport (GET SSE stream + POST to same-origin endpoint)."""

    def __init__(self, client: httpx.Client, sse_url: str, headers: dict[str, str],
                 deadline: float, cancelled: Callable[[], bool]):
        self._client = client
        self._sse_url = sse_url
        self._headers = dict(headers)
        self._deadline = deadline
        self._cancelled = cancelled
        self._counter = 0
        self._endpoint: str | None = None
        self._endpoint_ready = threading.Event()
        self._messages: queue.Queue[tuple[bool, Any]] = queue.Queue()
        self._stop_stream = threading.Event()
        self._stream_error: Exception | None = None
        self._thread = threading.Thread(target=self._reader, name="plugin-mcp-sse", daemon=True)
        self._thread.start()

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise PluginError("远程 MCP SSE 响应超时，不会自动重试。")
        return remaining

    def _reader(self) -> None:
        base_origin = _origin(self._sse_url)
        try:
            with self._client.stream(
                "GET",
                self._sse_url,
                headers={"Accept": "text/event-stream", **self._headers},
                timeout=self._remaining(),
            ) as response:
                if response.status_code >= 400:
                    raise PluginError(f"远程 MCP SSE 连接失败（HTTP {response.status_code}）。")
                for event_name, data in _iter_sse_events(response.iter_lines()):
                    if self._stop_stream.is_set() or self._cancelled():
                        return
                    if event_name == "endpoint":
                        candidate = validate_http_url(urljoin(self._sse_url, data.strip()))
                        if _origin(candidate) != base_origin:
                            raise PluginError("远程 MCP SSE 返回了跨源提交地址，已拒绝。")
                        self._endpoint = candidate
                        self._endpoint_ready.set()
                    elif event_name == "message":
                        self._messages.put((True, data))
        except Exception as exc:  # noqa: BLE001 — propagated to waiter thread
            if not self._stop_stream.is_set():
                self._stream_error = exc
                self._endpoint_ready.set()
                self._messages.put((False, exc))

    def _require_endpoint(self) -> str:
        while not self._endpoint_ready.wait(timeout=0.05):
            if self._cancelled():
                raise PluginError("插件操作已取消。")
            if time.monotonic() > self._deadline:
                raise PluginError("等待远程 MCP SSE endpoint 超时。")
        if self._stream_error is not None:
            if isinstance(self._stream_error, PluginError):
                raise self._stream_error
            raise PluginError(f"远程 MCP SSE 连接失败（{type(self._stream_error).__name__}）。")
        if not self._endpoint:
            raise PluginError("远程 MCP SSE 未返回有效的提交地址。")
        return self._endpoint

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        endpoint = self._require_endpoint()
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            response = self._client.post(
                endpoint,
                content=body,
                headers={"Content-Type": "application/json", **self._headers},
                timeout=self._remaining(),
            )
        except httpx.HTTPError as exc:
            raise PluginError(f"远程 MCP SSE 通知失败（{type(exc).__name__}）。") from exc
        if response.status_code >= 400:
            raise PluginError(f"远程 MCP SSE 拒绝通知（HTTP {response.status_code}）。")

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        endpoint = self._require_endpoint()
        self._counter += 1
        request_id = self._counter
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(body) > MAX_MESSAGE_BYTES:
            raise PluginError("插件请求超过大小限制。")
        try:
            response = self._client.post(
                endpoint,
                content=body,
                headers={"Content-Type": "application/json", **self._headers},
                timeout=self._remaining(),
            )
        except httpx.TimeoutException as exc:
            raise PluginError("远程 MCP 响应超时，不会自动重试。") from exc
        except httpx.HTTPError as exc:
            raise PluginError(f"远程 MCP 通信失败（{type(exc).__name__}）。") from exc
        if response.status_code >= 400:
            raise PluginError(f"远程 MCP 请求失败（HTTP {response.status_code}）。")

        # Some servers also reply inline in POST body; otherwise read SSE queue.
        content_type = (response.headers.get("content-type") or "").lower()
        if "application/json" in content_type and response.content:
            parsed = _parse_rpc_message(response.text, request_id)
            if parsed is not None:
                return parsed

        while True:
            if self._cancelled():
                raise PluginError("插件操作已取消。")
            remaining = self._remaining()
            try:
                ok, item = self._messages.get(timeout=min(0.05, remaining))
            except queue.Empty:
                continue
            if not ok:
                if isinstance(item, PluginError):
                    raise item
                raise PluginError(f"远程 MCP SSE 通信失败（{type(item).__name__}）。")
            parsed = _parse_rpc_message(item, request_id)
            if parsed is not None:
                return parsed

    def close(self) -> None:
        self._stop_stream.set()
        self._thread.join(timeout=1.0)


class MCPHttpClient:
    """Cancellable remote MCP runner matching the lifecycle expected by PluginManager."""

    def __init__(self, *, http_client_factory: Callable[[], httpx.Client] | None = None):
        self._cancelled = threading.Event()
        self._lock = threading.RLock()
        self._client: httpx.Client | None = None
        self._factory = http_client_factory

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def run(
        self,
        url: str,
        action: Callable,
        *,
        headers: dict[str, str] | None = None,
        transport: str = "streamable-http",
        require_events: bool = False,
        timeout: float,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Any:
        target_url = validate_http_url(url)
        if self._cancelled.is_set() or should_stop():
            raise PluginError("插件操作已取消，未连接远程服务。")
        deadline = time.monotonic() + timeout
        is_stopped = lambda: self._cancelled.is_set() or should_stop()  # noqa: E731

        client = (
            self._factory()
            if self._factory is not None
            else httpx.Client(follow_redirects=False, timeout=timeout, verify=verified_ssl_context(),
                              trust_env=urlsplit(target_url).hostname not in LOCAL_HTTP_HOSTS)
        )
        with self._lock:
            if is_stopped():
                client.close()
                raise PluginError("插件操作已取消，未连接远程服务。")
            self._client = client

        rpc: _StreamableHttpRPC | _LegacySseRPC | None = None
        try:
            if transport == "sse":
                rpc = _LegacySseRPC(client, target_url, headers or {}, deadline, is_stopped)
            else:
                rpc = _StreamableHttpRPC(client, target_url, headers or {}, deadline, is_stopped)
            initialized = rpc.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "PersonAI", "version": "0.3.0"},
            })
            if initialized.get("protocolVersion") not in SUPPORTED_PROTOCOL_VERSIONS:
                raise PluginError("远程插件不支持兼容的 MCP 工具协议版本。")
            if not isinstance(initialized.get("capabilities", {}).get("tools"), dict):
                raise PluginError("远程插件没有声明 MCP tools 能力。")
            if require_events:
                experimental = initialized["capabilities"].get("experimental")
                if not isinstance(experimental, dict) or not isinstance(experimental.get(EVENT_CAPABILITY), dict):
                    raise PluginError("远程插件没有声明 PersonAI 事件接收能力。")
            rpc.notify("notifications/initialized")
            return action(rpc)
        finally:
            if isinstance(rpc, _StreamableHttpRPC):
                rpc.close_session()
            elif isinstance(rpc, _LegacySseRPC):
                rpc.close()
            with self._lock:
                if self._client is client:
                    self._client = None
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
