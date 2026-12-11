"""Application assembly for builtin plugins; Qt and HTTP share this supervisor."""
from __future__ import annotations

import threading

from personai.common.event_bus import get_event_bus
from personai.common.log import get_logger
from personai.config import get_personai_dir
from personai.plugins.contracts import PluginDependency, PluginManifest
from personai.plugins.core_services import AGENT_HOST, CONTEXT, POLICY, MODELS, MEMORY
from personai.plugins.builtins.model_providers import ModelProvidersPlugin, MODEL_MANIFEST, MODEL_PLUGIN_ID
from personai.plugins.builtins.memory import MemoryPlugin, MEMORY_MANIFEST, MEMORY_PLUGIN_ID
from personai.plugins.host import PluginHost
from personai.plugins.services import ServiceRegistry

_log = get_logger('services.plugins')


def _agent_host():
    from personai.agent.host import get_agent_host
    return get_agent_host()


def _policy_engine():
    from personai.tools.policy_engine import get_policy_engine
    return get_policy_engine()


def _model_service():
    from personai.providers.model_service import ModelService
    return ModelService()


def _owner_namespace():
    """The owner's QQ namespace for memory eligibility, from the installed QQ
    package; "" without it (decisions 0013, 0014), so no QQ conversation
    counts as the owner's."""
    from personai.plugins import package_hooks
    return package_hooks.owner_namespace('qq')


QQ_PLUGIN_ID = 'builtin.qq'
GAL_PLUGIN_ID = 'builtin.gal'
BILIBILI_PLUGIN_ID = 'builtin.bilibili'
STUDY_PLUGIN_ID = 'builtin.study'
# Lifecycle shape of the official plugins, kept here so an absent package still
# has a catalog entry with the right dependencies.
_OFFICIAL_MANIFESTS = {
    QQ_PLUGIN_ID: PluginManifest(QQ_PLUGIN_ID, dependencies=(PluginDependency('builtin.model-providers'),),
                                 requires_services=(AGENT_HOST.name,)),
    GAL_PLUGIN_ID: PluginManifest(GAL_PLUGIN_ID),
    BILIBILI_PLUGIN_ID: PluginManifest(BILIBILI_PLUGIN_ID),
    STUDY_PLUGIN_ID: PluginManifest(STUDY_PLUGIN_ID),
}


class _AbsentPlugin:
    """Stands in for a first-party plugin whose code is not installed (0013):
    never enabled, so the catalog, diagnostics and settings keep working."""

    def enabled(self) -> bool:
        return False

    def status(self) -> dict:
        return {'state': 'disabled', 'error': 'not_installed', 'running': False}

    def start(self, context) -> None:
        raise RuntimeError('插件未安装')

    def stop(self, context) -> None:
        pass


def _load_official() -> dict:
    """Every official plugin in the catalog shipped with the app, checked and
    loaded (decision 0014): plugin ID -> LoadResult. The core imports no plugin
    code by name; what loads is what the catalog lists and the install holds."""
    from personai.plugins import official, official_install
    try:
        # Upgrade from a version that ran QQ/Gal in-process: install the
        # shipped packages for users who used them (once per plugin).
        installed = official_install.migrate_on_upgrade()
        if installed:
            _log.info('升级时自动安装官方插件：%s', ', '.join(installed))
    except Exception:  # noqa: BLE001 - never block startup on the migration
        _log.warning('官方插件升级迁移失败', exc_info=True)
    results = {}
    for plugin_id, entry in official.load_catalog().items():
        result = official.load(entry)
        if result.state != 'loaded':
            _log.info('官方插件 %s 未载入：%s', plugin_id, result.reason or result.state)
        results[plugin_id] = result
    return results


def _self_check(plugin) -> list[dict]:
    """A plugin's optional self-check, as [{"code", "message"}]. A plugin
    without one, or one that fails, reports nothing rather than breaking the
    status page."""
    check = getattr(plugin, 'self_check', None)
    if not callable(check):
        return []
    try:
        warnings = check()
    except Exception:  # noqa: BLE001
        _log.warning('插件自检失败', exc_info=True)
        return []
    return [{'code': str(w.get('code') or ''), 'message': str(w.get('message') or '')}
            for w in warnings or [] if isinstance(w, dict)]


def _host_services() -> ServiceRegistry:
    services = ServiceRegistry()
    services.register_factory(AGENT_HOST, _agent_host)
    services.register_factory(CONTEXT, lambda: services.get(AGENT_HOST).context_service)
    services.register_factory(POLICY, _policy_engine)
    services.register_factory(MODELS, _model_service)
    services.register_factory(MEMORY, lambda: services.get(AGENT_HOST).memory_service)
    return services


class ApplicationPluginService:
    def __init__(self, *, qq_plugin=None, gal_plugin=None, bilibili_plugin=None, study_plugin=None,
                 services=None, events=None, official=None):
        services = services if services is not None else _host_services()
        self.official = official if official is not None else _load_official()
        # Official packages installed or uninstalled through this service since
        # the load above; what runs is still what was loaded. The admin page
        # uses them to tell a reinstall waiting for a restart from a package
        # that failed its check, and a plugin stopped for uninstall is not
        # started again in this run.
        self._changed: set[str] = set()
        self._removed: set[str] = set()
        qq_loaded = self._loaded(QQ_PLUGIN_ID)
        self.qq_installed = qq_plugin is not None or qq_loaded is not None
        self._qq = qq_plugin if qq_plugin is not None else (
            qq_loaded.plugin() if qq_loaded is not None else _AbsentPlugin())
        self.host = PluginHost(services, events if events is not None else get_event_bus())
        try:
            services.owner(MODELS)
        except LookupError:
            services.register_factory(MODELS, _model_service)
        try:
            services.owner(MEMORY)
        except LookupError:
            services.register_factory(MEMORY, lambda: services.get(AGENT_HOST).memory_service)
        self.host.register(MODEL_MANIFEST, ModelProvidersPlugin())
        self.host.register(MEMORY_MANIFEST, MemoryPlugin(owner_namespace=_owner_namespace))
        self.host.register(_OFFICIAL_MANIFESTS[QQ_PLUGIN_ID], self._qq,
                           enabled=lambda: QQ_PLUGIN_ID not in self._removed and self._qq.enabled())
        gal_loaded = self._loaded(GAL_PLUGIN_ID)
        self.gal_installed = gal_plugin is not None or gal_loaded is not None
        self._gal = gal_plugin if gal_plugin is not None else (
            gal_loaded.plugin() if gal_loaded is not None else _AbsentPlugin())
        self.host.register(_OFFICIAL_MANIFESTS[GAL_PLUGIN_ID], self._gal,
                           enabled=lambda: GAL_PLUGIN_ID not in self._removed and self._gal.enabled())
        bili_loaded = self._loaded(BILIBILI_PLUGIN_ID)
        self.bilibili_installed = bilibili_plugin is not None or bili_loaded is not None
        self._bilibili = bilibili_plugin if bilibili_plugin is not None else (
            bili_loaded.plugin() if bili_loaded is not None else _AbsentPlugin())
        self.host.register(_OFFICIAL_MANIFESTS[BILIBILI_PLUGIN_ID], self._bilibili,
                           enabled=lambda: BILIBILI_PLUGIN_ID not in self._removed and self._bilibili.enabled())
        study_loaded = self._loaded(STUDY_PLUGIN_ID)
        self.study_installed = study_plugin is not None or study_loaded is not None
        self._study = study_plugin if study_plugin is not None else (
            study_loaded.plugin() if study_loaded is not None else _AbsentPlugin())
        self.host.register(_OFFICIAL_MANIFESTS[STUDY_PLUGIN_ID], self._study,
                           enabled=lambda: STUDY_PLUGIN_ID not in self._removed and self._study.enabled())
        # Settings, data routes, admin pages and the owner namespace follow the
        # installed package, not the running plugin (decisions 0014, 0017):
        # they stay available while a plugin is off or cannot connect.
        self._package_hooks = []
        for plugin_id, loaded, status in (
            (QQ_PLUGIN_ID, qq_loaded, lambda: self.qq_status()),
            (GAL_PLUGIN_ID, gal_loaded, None),
            (BILIBILI_PLUGIN_ID, bili_loaded, None),
            (STUDY_PLUGIN_ID, study_loaded, None),
        ):
            if loaded is not None:
                self._package_hooks += self._register_package(plugin_id, loaded, status)
        self._condition = threading.Condition()
        self._pending: set[str] = set()
        self._closed = False
        self._shutdown_requested = False
        self._thread = None
        from personai.services.health_service import HealthMonitor
        self.health = HealthMonitor(self.plugin_cards, events if events is not None else get_event_bus())

    def _loaded(self, plugin_id):
        result = self.official.get(plugin_id)
        return result if result is not None and result.state == 'loaded' else None

    def _register_package(self, plugin_id, loaded, status) -> list:
        """The package's own ``package.register_package`` (decision 0014), from
        the same checked package. ``status()`` reports the plugin for its admin
        page and card; ``restart()`` re-reads its enabled setting after a save."""
        import importlib
        try:
            hooks = importlib.import_module(loaded.module.__package__ + '.package')
            # Late-bound: looked up on the service at call time.
            return hooks.register_package(status=status, restart=lambda: self.restart(plugin_id))
        except Exception:  # noqa: BLE001 - a broken package leaves the core running
            # register_package() has already removed whatever it registered
            # before failing, so there is nothing to keep for shutdown.
            _log.warning('%s 插件包的设置与后台页面登记失败', plugin_id, exc_info=True)
            return []

    def start_background(self) -> bool:
        if not self.restart(QQ_PLUGIN_ID, GAL_PLUGIN_ID, BILIBILI_PLUGIN_ID, STUDY_PLUGIN_ID):
            return False
        return self.health.start()

    def restart_qq(self) -> bool:
        return self.restart(QQ_PLUGIN_ID)

    def restart(self, *plugin_ids: str) -> bool:
        """Coalesce settings changes; never join a plugin worker on the Qt thread.
        A restart reads the plugin's enabled setting again (start or stop)."""
        with self._condition:
            if self._closed:
                return False
            self._pending.update(plugin_ids)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='builtin-plugins', daemon=True)
                self._thread.start()
            return True

    def _run(self) -> None:
        try:
            while True:
                with self._condition:
                    if self._closed or not self._pending:
                        return
                    plugin_id = self._pending.pop()
                try:
                    # Memory is independent of QQ's enabled setting. Starting an
                    # adapter registers dependencies but makes no model request.
                    # A failed start retries here; pending cleanup still blocks it.
                    if self.host.status(MEMORY_PLUGIN_ID)['state'] in ('registered', 'failed'):
                        self.host.start(MEMORY_PLUGIN_ID)
                    self.host.restart(plugin_id)
                except Exception as exc:
                    _log.warning('内置插件启停失败 (%s)', type(exc).__name__)
        finally:
            with self._condition:
                self._thread = None
                # Recheck under the same lock: a request arriving between the
                # idle check and finally must not be left without a worker.
                if self._pending and not self._closed:
                    self._thread = threading.Thread(target=self._run, name='builtin-plugins', daemon=True)
                    self._thread.start()
                closed, shutdown = self._closed, self._shutdown_requested
            if shutdown:
                self.host.shutdown()
            elif closed:
                self.host.stop(QQ_PLUGIN_ID)

    def model_service(self):
        from personai.providers.registry import ProviderUnavailable
        with self._condition:
            if self._closed:
                raise ProviderUnavailable('应用正在退出，不能发起新的模型请求')
        state = self.host.status(MODEL_PLUGIN_ID)
        # The normal request path does not wait on QQ's lifecycle lock.
        if state['state'] in ('registered', 'starting'):
            if not self.host.start(MODEL_PLUGIN_ID):
                raise ProviderUnavailable('内置模型协议启动失败')
            state = self.host.status(MODEL_PLUGIN_ID)
        if state['closed'] or state['state'] != 'running':
            raise ProviderUnavailable('内置模型协议未就绪或已停止')
        return self.host.services.get(MODELS)

    def stop_ingress(self) -> bool:
        """Close new work before the desktop cancels runtimes and background jobs."""
        with self._condition:
            self._closed = True
            self._pending.clear()
        self.health.stop()
        return self.host.stop(QQ_PLUGIN_ID)

    def qq_status(self) -> dict:
        status = self._qq.status()
        lifecycle = self.host.status(QQ_PLUGIN_ID)
        with self._condition:
            pending = QQ_PLUGIN_ID in self._pending
        if lifecycle['state'] == 'disabled':
            status = {'state': 'disabled', 'error': '' if self.qq_installed else 'not_installed', 'running': False}
        elif lifecycle['state'] == 'failed' and not status.get('error'):
            status = {**status, 'state': 'failed', 'error': 'plugin_lifecycle'}
        return {**status, 'plugin': lifecycle, 'restartPending': pending, 'installed': self.qq_installed}

    def admin_pages(self) -> list[dict]:
        """The admin pages official packages declare (decision 0017), for the
        navigation: only those of plugins whose code is here and still installed."""
        from personai.plugins import official, package_hooks
        return [{'id': page.id, 'owner': page.owner, 'group': page.group, 'label': page.label,
                 'title': page.title, 'description': page.description, 'settings': page.settings,
                 'panels': list(page.panels), 'statusText': dict(page.status_text)}
                for page in package_hooks.pages() if official.is_available(page.owner)]

    def plugin_cards(self) -> list[dict]:
        """Diagnostics cards of the official packages that report a status
        (decision 0017): the plugin's own words, a link to its page. A status
        that fails to read shows as an error rather than breaking the page."""
        from personai.plugins import official, package_hooks
        cards = []
        for page in package_hooks.pages():
            if page.status is None or not official.is_available(page.owner):
                continue
            try:
                status = dict(page.status())
            except Exception:  # noqa: BLE001
                _log.warning('%s 状态读取失败', page.owner, exc_info=True)
                status = {'state': 'failed', 'error': 'status_unavailable'}
            card = {'owner': page.owner, 'title': page.title.split(' · ')[-1], 'page': page.id,
                    'status': status, 'statusText': dict(page.status_text)}
            if page.health is not None:
                try:
                    card['health'] = dict(page.health(status))
                except Exception:  # noqa: BLE001 - an unreadable status never resolves a fault
                    card['health'] = {'state': 'unknown'}
            cards.append(card)
        return cards

    def uninstall_official(self, plugin_id: str) -> dict:
        """Stop the running plugin, then remove its installed package. The
        stop must settle first (the plugin host releases tools, channels and
        workers); if it cannot, nothing is removed. QQ also withdraws what its
        full owner tier handed out (decision 0012), as leaving that tier does."""
        from personai.plugins import official_install

        def stop() -> bool:
            if plugin_id == QQ_PLUGIN_ID:
                self._revoke_qq_owner_grants()
            with self._condition:
                # Before the stop: the host reads this when it starts a plugin,
                # so a settings save that asks for a restart (now or later in
                # this run) leaves the uninstalled plugin stopped. Its code
                # stays in memory until PersonAI restarts.
                self._removed.add(plugin_id)
                self._pending.discard(plugin_id)
            return self.host.stop(plugin_id)
        try:
            return official_install.uninstall(plugin_id, stop=stop)
        except BaseException:
            with self._condition:
                self._removed.discard(plugin_id)  # still installed: it may run again
            raise

    def install_official(self, plugin_id: str, *, should_stop=lambda: False) -> dict:
        """Install from the bundle or official release; effective after a restart."""
        from personai.plugins import official_install
        return self._installed(official_install.install_available(plugin_id, should_stop=should_stop))

    def install_official_file(self, path) -> dict:
        """Install an official package zip the user picked."""
        from personai.plugins import official_install
        return self._installed(official_install.install_file(path))

    def _installed(self, result: dict) -> dict:
        with self._condition:
            self._changed.add(result['id'])
        return result

    def delete_official_data(self, plugin_id: str) -> dict:
        """Delete an uninstalled plugin's own data. Refused while this process
        still has the plugin's code loaded (uninstalled, restart pending): its
        settings page and stores are still reachable until the restart."""
        from personai.plugins import official_install
        from personai.plugins.official import OfficialPackageError
        if self._loaded(plugin_id) is not None:
            raise OfficialPackageError('请先重启 PersonAI，让插件完全退出后再删除数据')
        return official_install.delete_data(plugin_id)

    def _revoke_qq_owner_grants(self) -> None:
        loaded = self._loaded(QQ_PLUGIN_ID)
        if loaded is None:
            return
        import importlib
        package = loaded.module.__package__
        try:
            settings = importlib.import_module(package + '.channel').load_qq_settings(with_token=False)
            if settings.owner_access == 'full':
                importlib.import_module(package + '.owner_access').revoke_owner_full_access(
                    settings.bot_id, settings.owner_id)
        except Exception:  # noqa: BLE001 - the recheck at execution still refuses
            _log.warning('卸载 QQ 时收回主人完整权限出错；执行前的再次检查仍会拒绝旧授权', exc_info=True)

    def official_packages(self) -> dict:
        """The admin page's official plugin list: catalog, what this run loaded,
        what is installed on disk (takes effect after a restart), whether the
        app ships each package, the plugin's data, and its self-check."""
        from personai.plugins import official, official_install
        state = official_install.read_state()['plugins']
        with self._condition:
            changed, removed = set(self._changed), set(self._removed)
        rows = []
        for status in self.plugins_status():
            plugin_id = status['id']
            entry = official.load_catalog().get(plugin_id)
            record = state.get(plugin_id) if isinstance(state.get(plugin_id), dict) else {}
            disk = record.get('state') == 'installed' and record.get('version') == (entry.version if entry else '')
            # "Restart pending" only where a restart changes the outcome. An
            # install that failed its check at startup ("rejected") or that
            # this build cannot run ("unavailable") is also on disk and not
            # loaded; restarting gives the same result, so it keeps its own
            # state, unless it was reinstalled in this run.
            if status['load'] == 'loaded':
                pending = not disk or plugin_id in removed
            elif disk:
                pending = (status['load'] in ('not-installed', 'outdated')
                           or (status['load'] == 'rejected' and plugin_id in changed))
            else:
                pending = False
            if not disk and status['load'] in ('rejected', 'unavailable'):
                # Removed in this run: the startup verdict was about files
                # that are no longer there.
                status = {**status, 'load': 'not-installed', 'reason': ''}
            lacking = official.missing_requirement(entry) if entry else ''
            installable = entry is not None and not lacking and status['load'] != 'unavailable'
            if not installable:
                reason = (f'当前程序构建缺少 {lacking}，请使用包含该功能的程序包' if lacking
                          else status['reason'] or '当前程序构建不包含此扩展，请使用包含该功能的程序包')
                status = {**status, 'load': 'unavailable', 'reason': reason}
                pending = False
            rows.append({**status,
                         'installable': bool(installable),
                         'title': entry.title if entry else status['name'],
                         'version': entry.version if entry else '',
                         'onDisk': bool(disk),
                         'bundled': bool(entry and official_install.bundled_zip(entry)),
                         'archive': entry.archive if entry else '',
                         'restartPending': bool(entry) and pending,
                         'data': [p.relative_to(get_personai_dir()).as_posix()
                                  for p in official_install.data_paths(status['id'])]})
        return {'items': rows}

    def plugins_status(self) -> list[dict]:
        """The official plugins (decisions 0013, 0014) for the admin page: install
        state from the checked load, run state from the plugin host, and the
        plugin's own self-check warnings (e.g. Gal without the MFC runtime)."""
        rows = []
        for plugin_id, name, installed, plugin in (
            (QQ_PLUGIN_ID, 'QQ 连接', self.qq_installed, self._qq),
            (GAL_PLUGIN_ID, '游戏陪玩', self.gal_installed, self._gal),
            (BILIBILI_PLUGIN_ID, 'B站深度互动', self.bilibili_installed, self._bilibili),
            (STUDY_PLUGIN_ID, '学习资料库', self.study_installed, self._study),
        ):
            result = self.official.get(plugin_id)
            rows.append({'id': plugin_id, 'name': name, 'installed': installed,
                         'load': result.state if result is not None else 'not-in-catalog',
                         'reason': result.reason if result is not None else '',
                         'source': result.source if result is not None else '',
                         'lifecycle': self.host.status(plugin_id),
                         'warnings': _self_check(plugin) if installed else []})
        return rows

    def core_inventory(self) -> list[dict]:
        """Read-only status of host-owned builtin plugins for the plugin inventory view."""
        items = []
        for plugin_id, name, description in (
            (MODEL_PLUGIN_ID, '模型提供方服务', '管理已配置的聊天与视觉模型协议适配器'),
            (MEMORY_PLUGIN_ID, '记忆与摘要服务', '负责过往对话召回与长对话后台压缩'),
        ):
            lifecycle = self.host.status(plugin_id)
            items.append({
                'id': plugin_id,
                'name': name,
                'description': description,
                'state': lifecycle.get('state', 'unknown'),
                'running': lifecycle.get('state') == 'running',
                'error': str(lifecycle.get('error') or ''),
            })
        return items

    def memory_status(self) -> dict:
        """Lifecycle and job counts for diagnostics; no session ids or content."""
        lifecycle = self.host.status(MEMORY_PLUGIN_ID)
        status = {'state': lifecycle['state'], 'running': lifecycle['state'] == 'running',
                  'error': 'memory_lifecycle' if lifecycle['state'] == 'failed' else '', 'plugin': lifecycle,
                  'accepting': False, 'activeJobs': 0, 'recentFailures': 0, 'lastFailure': ''}
        if status['running']:
            memory = self.host.services.get(MEMORY).status()
            failures = [job.error for job in memory.recent if job.state == 'failed']
            status.update(accepting=memory.accepting, activeJobs=len(memory.active),
                          recentFailures=len(failures), lastFailure=failures[-1] if failures else '')
        return status

    def shutdown(self) -> bool:
        with self._condition:
            self._shutdown_requested = True
            self._closed = True
            self._pending.clear()
        health_stopped = self.health.stop()
        success = self.host.shutdown() and health_stopped
        for remove in reversed(self._package_hooks):
            remove()
        self._package_hooks = []
        if not success:
            _log.warning('内置插件仍有资源等待退出；已禁止重新启动')
        return success


_service = None
_service_lock = threading.Lock()


def get_application_plugins() -> ApplicationPluginService:
    global _service
    with _service_lock:
        if _service is None:
            _service = ApplicationPluginService()
            # Model-calling tools resolve the service through this supervisor
            # per use, so a stopped model plugin refuses those calls too.
            from personai.tools.registry import set_tool_models
            set_tool_models(_service.model_service)
        return _service
