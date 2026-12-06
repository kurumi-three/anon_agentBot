"""Lifecycle wrapper for the optional in-process Agent HTTP/WebSocket API."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import get_personai_dir, load_app_config
from personai.common.log import get_logger

_log = get_logger("agent_api_service")
_token_lock = threading.RLock()

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _as_port(value: Any, default: int = DEFAULT_PORT) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _env_or(name: str, fallback: Any) -> Any:
    return os.environ[name] if name in os.environ else fallback


@dataclass(frozen=True)
class AgentApiSettings:
    # Opening the standalone admin window starts this service on demand.
    # LAN binding still requires explicit opt-in.
    enabled: bool = False
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    api_token: str = field(default="", repr=False)
    allow_lan: bool = False

    @classmethod
    def load(cls) -> "AgentApiSettings":
        config = load_app_config().get("agentApi")
        section = config if isinstance(config, dict) else {}
        enabled = _as_bool(
            _env_or("PERSONAI_AGENT_API_ENABLED", section.get("enabled")),
            False,
        )
        host = str(
            _env_or("PERSONAI_AGENT_API_HOST", section.get("host", DEFAULT_HOST))
            or DEFAULT_HOST
        ).strip()
        port = _as_port(
            _env_or("PERSONAI_AGENT_API_PORT", section.get("port", DEFAULT_PORT))
        )
        token_value = _env_or(
            "PERSONAI_AGENT_API_TOKEN",
            section.get("apiToken", ""),
        )
        allow_lan = _as_bool(
            _env_or("PERSONAI_AGENT_API_ALLOW_LAN", section.get("allowLan")),
            False,
        )
        return cls(
            enabled=enabled,
            host=host,
            port=port,
            api_token=str(token_value or "").strip(),
            allow_lan=allow_lan,
        )


def _token_path() -> Path:
    return get_personai_dir() / "agent-api-token"


def load_or_create_api_token(path: Optional[Path | str] = None) -> str:
    """Return a persistent high-entropy local token without ever logging it."""
    target = Path(path) if path is not None else _token_path()
    with _token_lock:
        try:
            existing = target.read_text("utf-8").strip()
        except OSError:
            existing = ""
        if len(existing) >= 32:
            return existing
        token = secrets.token_urlsafe(48)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(token, "utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return token


def _is_loopback_host(host: str) -> bool:
    normalized = str(host or "").strip().lower()
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_agent_api_settings(settings: AgentApiSettings) -> None:
    if not str(settings.host or "").strip():
        raise ValueError("Agent API host must not be empty")
    if int(settings.port) < 1 or int(settings.port) > 65_535:
        raise ValueError("Agent API port must be between 1 and 65535")
    if settings.api_token and len(settings.api_token) < 32:
        raise ValueError("Agent API custom token must contain at least 32 characters")
    if not _is_loopback_host(settings.host) and not settings.allow_lan:
        raise ValueError(
            "Agent API LAN binding requires agentApi.allowLan=true"
        )


class AgentApiService:
    """Run one Uvicorn server on its own daemon thread and asyncio loop."""

    def __init__(
        self,
        settings: Optional[AgentApiSettings] = None,
        *,
        app_factory: Optional[Callable[..., Any]] = None,
        config_factory: Optional[Callable[..., Any]] = None,
        server_factory: Optional[Callable[[Any], Any]] = None,
        startup_timeout: float = 3.0,
    ) -> None:
        self.settings = settings or AgentApiSettings.load()
        self._app_factory = app_factory
        self._config_factory = config_factory
        self._server_factory = server_factory
        self._startup_timeout = max(0.1, float(startup_timeout))
        self._server: Any = None
        self._thread: Optional[threading.Thread] = None
        self._finished = threading.Event()
        self._state = "disabled" if not self.settings.enabled else "stopped"
        self._error = ""
        self._admin_token = ""
        self._lock = threading.RLock()

    @property
    def running(self) -> bool:
        with self._lock:
            thread = self._thread
            server = self._server
            return bool(
                thread is not None
                and thread.is_alive()
                and server is not None
                and getattr(server, "started", False)
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = self._state
            thread = self._thread
            server = self._server
            if (
                state == "starting"
                and thread is not None
                and thread.is_alive()
                and server is not None
                and getattr(server, "started", False)
            ):
                state = "running"
                self._state = state
            return {
                "enabled": bool(self.settings.enabled),
                "running": state == "running",
                "state": state,
                "host": self.settings.host,
                "port": int(self.settings.port),
                "allowLan": bool(self.settings.allow_lan),
                "error": self._error,
            }

    def warm_local_admin(self) -> bool:
        """Silently start the local loopback HTTP service in the background so opening Settings has zero cold-start lag."""
        from dataclasses import replace

        with self._lock:
            if self.running or self._state == "starting":
                return True
            if not _is_loopback_host(self.settings.host):
                return False
            if not self.settings.enabled:
                self.settings = replace(self.settings, enabled=True)
        return self.start()

    def start(self) -> bool:
        with self._lock:
            if not self.settings.enabled:
                self._state = "disabled"
                return False
            if self._thread is not None and self._thread.is_alive():
                return self.running or self._state == "starting"
            try:
                validate_agent_api_settings(self.settings)
                app_factory = self._app_factory
                config_factory = self._config_factory
                server_factory = self._server_factory
                if (
                    app_factory is None
                    or config_factory is None
                    or server_factory is None
                ):
                    import uvicorn

                    from personai.agent.api import create_agent_api_app

                    app_factory = app_factory or create_agent_api_app
                    config_factory = config_factory or uvicorn.Config
                    server_factory = server_factory or uvicorn.Server
                api_token = self.settings.api_token or load_or_create_api_token()
                api_app = app_factory(api_token=api_token)
                self._admin_token = api_token
                config = config_factory(
                    api_app,
                    host=self.settings.host,
                    port=int(self.settings.port),
                    workers=1,
                    loop="asyncio",
                    reload=False,
                    access_log=False,
                    log_config=None,
                    lifespan="on",
                    limit_concurrency=64,
                    backlog=128,
                    timeout_keep_alive=5,
                    ws_max_size=64 * 1024,
                    ws_max_queue=32,
                )
                server = server_factory(config)
            except Exception as exc:  # noqa: BLE001
                self._state = "failed"
                self._error = f"{type(exc).__name__}: Agent API configuration failed"
                _log.error(self._error)
                return False
            self._server = server
            self._finished.clear()
            self._state = "starting"
            self._error = ""
            thread = threading.Thread(
                target=self._run_server,
                args=(server,),
                name="PersonAI-AgentAPI",
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001
                self._thread = None
                self._server = None
                self._state = "failed"
                self._error = f"{type(exc).__name__}: Agent API thread failed"
                _log.error(self._error)
                return False
            if not _is_loopback_host(self.settings.host):
                _log.warning(
                    "Agent API is bound to a trusted LAN without TLS; "
                    "do not expose this port to public or untrusted networks"
                )
        # Binding and ASGI startup continue on the daemon thread. The Qt main
        # thread is never held waiting for a port or network stack.
        return True

    def _run_server(self, server: Any) -> None:
        failure = ""
        try:
            async def serve_and_track() -> None:
                task = asyncio.create_task(server.serve())
                while not task.done() and not getattr(server, "started", False):
                    await asyncio.sleep(0.01)
                if getattr(server, "started", False):
                    with self._lock:
                        if self._server is server and self._state == "starting":
                            self._state = "running"
                    _log.info(
                        "Agent API started on %s:%s",
                        self.settings.host,
                        self.settings.port,
                    )
                await task

            asyncio.run(serve_and_track())
        except BaseException as exc:  # Uvicorn may raise SystemExit on bind failure.
            failure = f"{type(exc).__name__}: Agent API server failed"
        finally:
            with self._lock:
                if self._server is server:
                    if failure:
                        self._state = "failed"
                        self._error = failure
                    elif self._state not in {"failed", "disabled"}:
                        self._state = "stopped"
            self._finished.set()
            if failure:
                _log.error(failure)

    def wait_until_ready(self, timeout: Optional[float] = None) -> bool:
        """Wait only for tests/diagnostics; normal desktop startup never calls it."""
        deadline = time.monotonic() + (
            self._startup_timeout if timeout is None else max(0.0, float(timeout))
        )
        while time.monotonic() < deadline:
            status = self.status()
            if status["state"] == "running":
                return True
            if status["state"] in {"failed", "stopped", "disabled"}:
                return False
            self._finished.wait(0.01)
        return self.running

    def stop(self, timeout: float = 5.0) -> None:
        try:
            self._stop_impl(timeout)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._state = "failed"
                self._error = f"{type(exc).__name__}: Agent API shutdown failed"
            _log.error(self._error)

    def _stop_impl(self, timeout: float) -> None:
        with self._lock:
            thread = self._thread
            server = self._server
            if thread is None or not thread.is_alive() or server is None:
                if self.settings.enabled and self._state != "failed":
                    self._state = "stopped"
                return
            self._state = "stopping"
            server.should_exit = True
        if thread is not threading.current_thread():
            thread.join(max(0.0, float(timeout)))
            if thread.is_alive():
                server.force_exit = True
                thread.join(1.0)
        with self._lock:
            if thread.is_alive():
                self._state = "failed"
                self._error = "TimeoutError: Agent API shutdown timed out"
            else:
                self._state = "stopped"
                self._thread = None
                self._server = None


_default_service: Optional[AgentApiService] = None
_default_service_lock = threading.Lock()


def get_agent_api_service() -> AgentApiService:
    global _default_service
    with _default_service_lock:
        if _default_service is None:
            _default_service = AgentApiService()
        return _default_service
