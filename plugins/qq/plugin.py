"""QQ adapter: one activation owns one transport service and all its workers."""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from .channel import load_qq_settings
from personai.plugins.context import PluginContext
from personai.plugins.contracts import PluginDependency, PluginManifest
from personai.plugins.core_services import AGENT_HOST
from personai.plugins.services import ServiceKey

if TYPE_CHECKING:
    from .service import QQChannelService

QQ_PLUGIN_ID = 'builtin.qq'
QQ_MANIFEST = PluginManifest(QQ_PLUGIN_ID,
    dependencies=(PluginDependency('builtin.model-providers'),), requires_services=(AGENT_HOST.name,))
QQ_CHANNEL: ServiceKey[QQChannelService] = ServiceKey('builtin.qq.channel')


class QQPlugin:
    def __init__(self, *, settings_loader=load_qq_settings, service_factory=None):
        self._settings_loader = settings_loader
        self._factory = service_factory
        self._service = None
        self._lock = threading.Lock()

    def enabled(self) -> bool:
        return self._settings_loader(with_token=False).enabled

    def status(self) -> dict:
        with self._lock:
            service = self._service
        return service.status() if service is not None else {'state': 'disabled', 'error': '', 'running': False}

    def start(self, context: PluginContext) -> None:
        factory = self._factory
        if factory is None:
            from .service import QQChannelService
            factory = QQChannelService
        service = factory(settings_loader=self._settings_loader, host=context.require(AGENT_HOST))
        # Channel rules for QQ sessions (0010 execution check, 0012 owner tier),
        # withdrawn when the plugin stops (decision 0013).
        from .turns import plugin_channel
        from .group_history import register_owner_qq_tools
        context.contribute_channel(plugin_channel())
        context.contribute_tools(register_owner_qq_tools)
        # Register stop before starting the thread, so exceptions cannot orphan it.
        context.own('qq-channel', service.stop)
        with self._lock:
            self._service = service
        context.provide(QQ_CHANNEL, service)
        if not service.start():
            raise RuntimeError('QQ worker did not start')

    def stop(self, context: PluginContext) -> None:
        # The context settles channel workers before marking this activation stopped.
        pass
