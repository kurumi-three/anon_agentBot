"""Resource management and bounded background operations for the Web console."""
from __future__ import annotations

import threading
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import Request
from pydantic import Field, StrictBool

from personai.admin import config as admin_config, store as admin_store
from personai.common import event_bus, settings_store
from personai.admin.api import Input, Revision
from personai.config import load_app_config


class ConfigEdit(Revision):
    values: dict


class PluginConfigEdit(Revision):
    values: dict = Field(default_factory=dict, repr=False)
    clearSecrets: list[str] = Field(default_factory=list, max_length=12)


class Action(Input):
    action: Literal['project.add', 'project.remove', 'project.activate', 'pack.toggle',
        'plugin.install', 'plugin.import_mcp', 'plugin.enable', 'plugin.disable', 'plugin.uninstall', 'plugin.trust',
        'plugin.upgrade', 'plugin.link_dev', 'plugin.reload',
        'market.install', 'market.refresh', 'market.source',
        'official.install', 'official.install_file', 'official.uninstall', 'official.delete_data',
        'recall.import', 'recall.index', 'recall.probe', 'provider.probe', 'speech.probe',
        'speech.model_download', 'speech.preview', 'speech.cancel']
    id: str = Field(default='', max_length=200)
    revision: str = Field(default='', max_length=64)
    generation: str = Field(default='', max_length=32)
    path: str = Field(default='', max_length=4000)
    name: str = Field(default='', max_length=200)
    text: str = Field(default='', max_length=16000)
    python: str = Field(default='', max_length=4000)
    digest: str = Field(default='', max_length=64)
    enabled: StrictBool = False
    confirmed: StrictBool = False
    trustPolicy: Literal['ask', 'auto-read', 'auto-all'] = 'ask'


class JobCancelled(RuntimeError):
    pass


class Jobs:
    def __init__(self):
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(2)
        self._items = {}

    def start(self, work, sanitize, *, cancel_on_return=True):
        if not self._slots.acquire(blocking=False):
            raise ValueError('已有两个管理操作正在执行，请稍后再试。')
        job_id, stop = uuid.uuid4().hex, threading.Event()
        with self._lock:
            for key in list(self._items):
                if len(self._items) < 100:
                    break
                if self._items[key]['state'] != 'running':
                    del self._items[key]
            self._items[job_id] = {'id': job_id, 'state': 'running', 'result': None, 'error': '', '_stop': stop}

        def run():
            try:
                value = sanitize(work(stop.is_set))
                state = 'cancelled' if cancel_on_return and stop.is_set() else 'completed'
                self._finish(job_id, result=value, state=state)
            except JobCancelled as exc:
                self._finish(job_id, state='cancelled', error=sanitize(str(exc)))
            except Exception as exc:
                from personai.common.log import get_logger
                get_logger('admin').warning('管理操作失败 (%s)', type(exc).__name__)
                message = str(exc) if isinstance(exc, (ValueError, RuntimeError, OSError)) else '管理操作失败，请查看日志。'
                self._finish(job_id, state='failed', error=sanitize(message))
            finally:
                self._slots.release()
        threading.Thread(target=run, name='admin-operation', daemon=True).start()
        return self.get(job_id)

    def _finish(self, job_id, **changes):
        with self._lock:
            self._items[job_id].update(changes)

    def get(self, job_id):
        with self._lock:
            if job_id not in self._items:
                raise ValueError('操作记录不存在，服务可能已重启。请刷新检查实际结果。')
            return {k: v for k, v in self._items[job_id].items() if k != '_stop'}

    def cancel(self, job_id):
        with self._lock:
            self.get(job_id)
            self._items[job_id]['_stop'].set()
        return self.get(job_id)


def resources(kind):
    if kind == 'market':
        from personai.plugins.marketplace import snapshot
        return snapshot()
    if kind == 'projects':
        from personai.workspace import workspaces
        rows = workspaces.list_workspaces()
    elif kind == 'packs':
        from personai.plugins.pack_loader import list_pack_summaries
        rows = [asdict(p) for p in list_pack_summaries()]
    elif kind == 'plugins':
        from personai.plugins.manager import get_plugin_manager, default_python, isolation_status
        items = get_plugin_manager().list_plugins()
        for item in items:
            runtime = (item.get('manifest') or {}).get('runtime')
            if isinstance(runtime, dict) and runtime.get('kind') == 'http' and isinstance(runtime.get('headers'), dict):
                runtime['headers'] = {k: '***' for k in runtime['headers']}
        return {'items': items, 'defaultPython': default_python(),
                'isolation': isolation_status()}
    elif kind == 'official-plugins':
        from personai.services.plugin_host_service import get_application_plugins
        return get_application_plugins().official_packages()
    elif kind == 'diagnostics':
        from personai.common.diagnostics import load_runtime_diagnostics
        from personai.services.agent_api_service import get_agent_api_service
        from personai.services.plugin_host_service import get_application_plugins
        plugins = get_application_plugins()
        return {**load_runtime_diagnostics(), 'agentApi': get_agent_api_service().status(),
                'pluginCards': plugins.plugin_cards(), 'memory': plugins.memory_status(),
                'optionalPlugins': plugins.plugins_status()}
    else:
        raise ValueError('未知管理页面')
    return {'items': rows, 'revision': admin_store.revision(rows)}


def _official_action(action, body):
    """Official plugin packages (decision 0014). Changes take effect after a
    restart; packages come only from the app or a zip the user picks, and are
    accepted only when they match the catalog."""
    from personai.plugins.official import OfficialPackageError
    from personai.services.plugin_host_service import get_application_plugins
    try:
        if action == 'official.install':
            result = get_application_plugins().install_official(body.id)
        elif action == 'official.install_file':
            result = get_application_plugins().install_official_file(Path(body.path))
        elif action == 'official.uninstall':
            result = get_application_plugins().uninstall_official(body.id)
        else:
            removed = get_application_plugins().delete_official_data(body.id)['removed']
            return {'message': '已删除插件数据：' + ('、'.join(removed) if removed else '没有可删除的文件'),
                    'removed': removed}
    except OfficialPackageError as exc:
        raise ValueError(str(exc)) from None
    verb = '已卸载' if action == 'official.uninstall' else '已安装'
    return {'message': f'{verb}，重启 PersonAI 后生效。', **result}


def perform(body, should_stop=lambda: False):
    action = body.action
    if action in {'plugin.enable', 'plugin.uninstall', 'plugin.trust', 'plugin.upgrade', 'recall.import', 'recall.index',
                  'official.uninstall', 'official.delete_data'} and not body.confirmed:
        raise ValueError('请先确认该操作。')
    if action.startswith('official.'):
        return _official_action(action, body)
    if action == 'plugin.upgrade':
        from personai.plugins import marketplace
        from personai.plugins.manager import PluginUpgradeCancelled
        try:
            return marketplace.upgrade(body.id, body.revision, expected_generation=body.generation,
                                       should_stop=should_stop)
        except PluginUpgradeCancelled as exc:
            raise JobCancelled(str(exc)) from None
    if action.startswith('market.'):
        from personai.plugins import marketplace
        if action == 'market.source':
            return marketplace.set_source(body.path, body.revision)
        if action == 'market.refresh':
            return marketplace.refresh(should_stop)
        return marketplace.install(body.id, body.revision, should_stop)
    if action.startswith('project.'):
        from personai.workspace import workspaces
        with settings_store._settings_lock:
            admin_store.check_revision(workspaces.list_workspaces(), body.revision)
            if action == 'project.add':
                result = workspaces.add_workspace(body.path, body.name or None)
            elif action == 'project.activate':
                if not workspaces.set_active(body.id):
                    raise ValueError('项目不存在')
                result = {'message': '已切换项目'}
            else:
                workspaces.remove_workspace(body.id)
                result = {'message': '已移除登记，项目文件保留'}
        event_bus.publish('admin.settings_changed', {'section': 'projects'}, source='admin')
        return result
    if action == 'pack.toggle':
        from personai.plugins import pack_loader
        with settings_store._settings_lock:
            admin_store.check_revision(resources('packs')['items'], body.revision)
            return asdict(pack_loader.set_pack_enabled(body.id, body.enabled))
    if action.startswith('plugin.'):
        from personai.plugins.manager import get_plugin_manager
        manager = get_plugin_manager()
        if action == 'plugin.trust':
            from personai.plugins.manager import PluginRevisionConflict
            from personai.plugins.package import PluginError
            try:
                manager.set_trust_policy(body.id, body.trustPolicy, expected_generation=body.revision)
            except PluginRevisionConflict as exc:
                raise admin_store.EditConflict(str(exc)) from None
            except PluginError as exc:
                raise ValueError(str(exc)) from None
            return {'message': '插件信任策略已保存'}
        if action == 'plugin.install':
            return manager.install(Path(body.path))
        if action == 'plugin.link_dev':
            record = manager.link_dev(Path(body.path))
            return {'message': f"已以开发模式链接「{record['manifest']['name']}」（默认停用）", 'plugin': record}
        if action == 'plugin.reload':
            record = manager.reload_dev(body.id, python=body.python, should_stop=should_stop)
            state_text = '并重新启用' if record.get('enabled') else '（当前为停用）'
            return {'message': f"开发插件已重新加载{state_text}", 'plugin': record}
        if action == 'plugin.import_mcp':
            records = manager.install_mcp_servers(body.text)
            names = '、'.join(r['manifest']['name'] for r in records)
            return {'message': f'已导入 {len(records)} 个 MCP 服务（默认停用）：{names}', 'items': records}
        if action == 'plugin.enable':
            return manager.enable(body.id, trusted=True, python=body.python, expected_digest=body.digest)
        if action == 'plugin.disable':
            manager.disable(body.id)
        else:
            manager.uninstall(body.id)
        return {'message': '插件操作完成'}
    if action.startswith('recall.'):
        from personai.memory import recall as conversation_memory, embeddings as memory_embeddings, facts as memory
        if action == 'recall.probe':
            return memory_embeddings.probe()
        if not memory.is_auto_memory_enabled() or not memory_embeddings.load_settings()['enabled']:
            raise ValueError('请先开启自动记忆和过往对话记录')
        if action == 'recall.import':
            return conversation_memory.import_history(should_stop=should_stop)
        if memory_embeddings.configured() is None:
            raise ValueError('请先配置并启用向量接口')
        return {'indexed': conversation_memory.index_pending(batches=125, should_stop=should_stop)}
    if action == 'provider.probe':
        from personai.providers.model_config import ModelConfig
        from personai.services.model_access import get_model_service
        provider = next((p for p in settings_store.load_provider_settings().providers if p['id'] == body.id), None)
        if not provider:
            raise ValueError('Provider 不存在')
        ok, message = get_model_service().test_connection(ModelConfig(provider['baseUrl'], provider.get('apiKey', ''), provider['model'], provider.get('temperature', 0.7), protocol=provider.get('protocol', 'openai'), thinking_mode=provider.get('thinkingMode', 'default')))
        return {'ok': ok, 'message': message}
    if action == 'speech.probe':
        from personai.speech.tts_engines import probe_tts_service
        return asdict(probe_tts_service(load_app_config()))
    if action == 'speech.model_download':
        from personai.speech.model_download import download_local_model
        return download_local_model(body.id, should_stop=should_stop)
    if action in {'speech.preview', 'speech.cancel'}:
        from personai.admin.desktop import preview_voice, cancel_preview
        return preview_voice(body.text) if action == 'speech.preview' else cancel_preview(body.id)
    raise ValueError('不支持的管理操作')


def register(router, success, operation, sanitizer):
    jobs = Jobs()

    @router.get('/config/{section}')
    def config(section: str, request: Request):
        return success(request, operation(admin_config.snapshot, section))

    @router.put('/config/{section}')
    def save_config(section: str, body: ConfigEdit, request: Request):
        return success(request, operation(admin_config.save, section, body.revision, body.values))

    @router.get('/resources/{kind}')
    def list_resources(kind: str, request: Request):
        return success(request, sanitizer(operation(resources, kind)))

    @router.get('/plugins/{plugin_id}/config')
    def plugin_config(plugin_id: str, request: Request):
        def _load():
            from personai.plugins.manager import get_plugin_manager
            from personai.plugins.package import PluginError
            try:
                return get_plugin_manager().get_plugin_config(plugin_id)
            except PluginError as exc:
                raise ValueError(str(exc)) from None
        return success(request, operation(_load))

    @router.put('/plugins/{plugin_id}/config')
    def save_plugin_config(plugin_id: str, body: PluginConfigEdit, request: Request):
        def _save():
            from personai.plugins.manager import PluginRevisionConflict, get_plugin_manager
            from personai.plugins.package import PluginError
            try:
                return get_plugin_manager().save_plugin_config(
                    plugin_id,
                    values=body.values,
                    clear_secrets=body.clearSecrets,
                    expected_revision=body.revision,
                )
            except PluginRevisionConflict as exc:
                raise admin_store.EditConflict(str(exc)) from None
            except PluginError as exc:
                raise ValueError(str(exc)) from None
        return success(request, operation(_save))

    @router.post('/actions')
    def action(body: Action, request: Request):
        # Cancellation must remain available while the two worker slots are busy.
        if body.action in {'plugin.disable', 'plugin.trust', 'speech.cancel'}:
            return success(request, {'state': 'completed', 'result': sanitizer(operation(perform, body))})
        # The upgrade owns its cancellation boundary at the commit.
        return success(request, operation(jobs.start, lambda stop: perform(body, stop), sanitizer,
                                          cancel_on_return=body.action != 'plugin.upgrade'))

    @router.get('/jobs/{job_id}')
    def job(job_id: str, request: Request):
        return success(request, operation(jobs.get, job_id))

    @router.delete('/jobs/{job_id}')
    def cancel_job(job_id: str, request: Request):
        return success(request, operation(jobs.cancel, job_id))

    @router.get('/voice-preview/{preview_id}')
    def voice_status(preview_id: str, request: Request):
        from personai.admin.desktop import preview_status
        return success(request, operation(preview_status, preview_id))

    @router.get('/backup')
    def backup():
        import tempfile
        from fastapi.responses import FileResponse
        from starlette.background import BackgroundTask
        from personai.common.data_manager import export_backup, default_backup_filename
        temp = tempfile.TemporaryDirectory(prefix='personai-backup-')
        try:
            path = export_backup(Path(temp.name) / default_backup_filename())
        except Exception:
            temp.cleanup()
            raise
        return FileResponse(path, filename=path.name, media_type='application/zip',
                            headers={'Cache-Control': 'no-store'}, background=BackgroundTask(temp.cleanup))
