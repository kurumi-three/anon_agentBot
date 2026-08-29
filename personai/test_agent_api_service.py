from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.services import agent_api_service as service_module
from personai.services.agent_api_service import (
    AgentApiService,
    AgentApiSettings,
    load_or_create_api_token,
    validate_agent_api_settings,
)

TOKEN = "service-test-token-" + "x" * 40


class FakeConfig:
    def __init__(self, app, **kwargs) -> None:
        self.app = app
        self.kwargs = dict(kwargs)


class FakeServer:
    def __init__(self, config) -> None:
        self.config = config
        self.started = False
        self.should_exit = False
        self.force_exit = False
        self.entered = threading.Event()
        self.exited = threading.Event()

    async def serve(self) -> None:
        self.entered.set()
        self.started = True
        try:
            while not self.should_exit and not self.force_exit:
                await asyncio.sleep(0.005)
        finally:
            self.exited.set()


class FailingServer(FakeServer):
    async def serve(self) -> None:
        self.entered.set()
        raise OSError("sensitive bind detail must not escape")


class AgentApiServiceTest(unittest.TestCase):
    @staticmethod
    def _service(
        settings: AgentApiSettings,
        server_class=FakeServer,
    ) -> tuple[AgentApiService, list[FakeServer]]:
        servers: list[FakeServer] = []

        def make_server(config):
            server = server_class(config)
            servers.append(server)
            return server

        service = AgentApiService(
            settings,
            app_factory=lambda **_: object(),
            config_factory=FakeConfig,
            server_factory=make_server,
            startup_timeout=0.5,
        )
        return service, servers

    def test_defaults_are_disabled_and_loopback(self) -> None:
        with patch.object(service_module, "load_app_config", return_value={}), patch.dict(
            os.environ,
            {},
            clear=True,
        ):
            settings = AgentApiSettings.load()
        self.assertEqual(settings, AgentApiSettings())
        service, servers = self._service(settings)
        self.assertFalse(service.start())
        self.assertEqual(service.status()["state"], "disabled")
        self.assertEqual(servers, [])

    def test_environment_overrides_app_config(self) -> None:
        config = {
            "agentApi": {
                "enabled": False,
                "host": "127.0.0.2",
                "port": 9000,
                "apiToken": "config-token",
                "allowLan": False,
            }
        }
        environment = {
            "PERSONAI_AGENT_API_ENABLED": "true",
            "PERSONAI_AGENT_API_HOST": "0.0.0.0",
            "PERSONAI_AGENT_API_PORT": "9876",
            "PERSONAI_AGENT_API_TOKEN": TOKEN,
            "PERSONAI_AGENT_API_ALLOW_LAN": "1",
        }
        with patch.object(
            service_module,
            "load_app_config",
            return_value=config,
        ), patch.dict(os.environ, environment, clear=True):
            settings = AgentApiSettings.load()
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.host, "0.0.0.0")
        self.assertEqual(settings.port, 9876)
        self.assertEqual(settings.api_token, TOKEN)
        self.assertTrue(settings.allow_lan)

    def test_generated_token_is_persistent_and_never_in_status_or_repr(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "agent-api-token"
            first = load_or_create_api_token(path)
            second = load_or_create_api_token(path)
            self.assertEqual(first, second)
            self.assertGreaterEqual(len(first), 32)
            settings = AgentApiSettings(enabled=True, api_token=first)
            service, _ = self._service(settings)
            self.assertNotIn(first, repr(settings))
            self.assertNotIn(first, str(service.status()))

    def test_lan_requires_explicit_opt_in_and_custom_token_strength(self) -> None:
        with self.assertRaises(ValueError):
            validate_agent_api_settings(
                AgentApiSettings(True, "0.0.0.0", 8765, TOKEN, False)
            )
        validate_agent_api_settings(
            AgentApiSettings(True, "0.0.0.0", 8765, TOKEN, True)
        )
        with self.assertRaises(ValueError):
            validate_agent_api_settings(
                AgentApiSettings(True, "127.0.0.1", 8765, "short", False)
            )

    def test_daemon_server_start_stop_status_and_config_are_idempotent(self) -> None:
        settings = AgentApiSettings(True, "127.0.0.1", 8765, TOKEN, False)
        service, servers = self._service(settings)
        self.assertTrue(service.start())
        self.assertTrue(service.wait_until_ready(0.5))
        self.assertTrue(service.start())
        self.assertEqual(len(servers), 1)
        self.assertIsNotNone(service._thread)
        self.assertTrue(service._thread.daemon)
        self.assertTrue(service.status()["running"])
        config = servers[0].config.kwargs
        self.assertEqual(config["workers"], 1)
        self.assertEqual(config["loop"], "asyncio")
        self.assertFalse(config["reload"])
        self.assertEqual(config["ws_max_size"], 64 * 1024)
        self.assertEqual(config["limit_concurrency"], 64)
        service.stop()
        service.stop()
        self.assertTrue(servers[0].exited.wait(0.5))
        self.assertEqual(service.status()["state"], "stopped")
        self.assertFalse(service.running)

    def test_async_server_failure_is_contained_and_sanitized(self) -> None:
        settings = AgentApiSettings(True, "127.0.0.1", 8765, TOKEN, False)
        service, servers = self._service(settings, FailingServer)
        self.assertTrue(service.start())
        self.assertFalse(service.wait_until_ready(0.5))
        self.assertTrue(servers[0].entered.wait(0.5))
        status = service.status()
        self.assertEqual(status["state"], "failed")
        self.assertIn("OSError", status["error"])
        self.assertNotIn("sensitive bind detail", status["error"])
        service.stop()

    def test_thread_start_failure_cannot_escape_into_the_desktop(self) -> None:
        settings = AgentApiSettings(True, "127.0.0.1", 8765, TOKEN, False)
        service, _ = self._service(settings)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("boom")):
            self.assertFalse(service.start())
        status = service.status()
        self.assertEqual(status["state"], "failed")
        self.assertNotIn("boom", status["error"])

    def test_app_mounts_start_and_both_shutdown_paths(self) -> None:
        source = Path(service_module.__file__).resolve().parent.parent.joinpath(
            "app.py"
        ).read_text("utf-8")
        self.assertIn("get_agent_api_service()", source)
        # start 已从 exec() 前的裸调用改成事件循环起来后统一拉起(_start_services),
        # 免得和窗口首帧抢主线程;这里仍要钉住「确实被接线 + 确实被调度」。
        self.assertIn('("Agent API", agent_api.start)', source)
        self.assertIn("QTimer.singleShot(400, _start_services)", source)
        self.assertIn('lifecycle.add("Agent API", agent_api.stop)', source)
        self.assertIn("app.aboutToQuit.connect(lifecycle.shutdown)", source)


if __name__ == "__main__":
    unittest.main()
