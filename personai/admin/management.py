"""Resource management and bounded background operations for the Web console."""
from __future__ import annotations

import ipaddress
import threading
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import Request
from pydantic import Field, StrictBool

from personai.admin import config as admin_config, store as admin_store
from personai.common import settings_store
from personai.admin.api import Input, Revision
from personai.config import load_app_config


class ConfigEdit(Revision):
    values: dict


class OpenInstructionFile(Input):
    path: str = Field(default='', max_length=4000)


class VersionCheckInput(Input):
    force: StrictBool = False


class OpenReleaseInput(Input):
    url: str = Field(default='', max_length=2000)


class PluginConfigEdit(Revision):
    values: dict = Field(default_factory=dict, repr=False)
    clearSecrets: list[str] = Field(default_factory=list, max_length=12)


class VectorModelEdit(Revision):
    mode: Literal['off', 'local', 'remote'] = 'off'
    baseUrl: str = Field(default='', max_length=2000)
    model: str = Field(default='', max_length=200)
    credential: str | None = Field(default=None, max_length=4000, repr=False)
    clearCredential: StrictBool = False
    vectorBackend: Literal['auto', 'exact'] = 'auto'
    similarityThreshold: float | int = Field(default=0.55, ge=0, le=1)


class VectorModelProbe(Input):
    mode: Literal['local', 'remote'] = 'remote'
    baseUrl: str = Field(default='', max_length=2000)
    model: str = Field(default='', max_length=200)
    credential: str | None = Field(default=None, max_length=4000, repr=False)


class DecisionModelEdit(Revision):
    mode: Literal['off', 'local', 'remote'] = 'off'
    baseUrl: str = Field(default='', max_length=2000)
    model: str = Field(default='', max_length=200)
    protocol: Literal['decisions', 'openai', 'openai-responses', 'anthropic'] = 'decisions'
    credential: str | None = Field(default=None, max_length=4000, repr=False)
    clearCredential: StrictBool = False
    localModel: Literal['multilingual', 'typed-decisions', 'english'] = 'multilingual'


class DecisionModelProbe(Input):
    clearCredential: StrictBool = False
    mode: Literal['local', 'remote'] = 'remote'
    baseUrl: str = Field(default='', max_length=2000)
    model: str = Field(default='', max_length=200)
    protocol: Literal['decisions', 'openai', 'openai-responses', 'anthropic'] = 'decisions'
    credential: str | None = Field(default=None, max_length=4000, repr=False)
    localModel: Literal['multilingual', 'typed-decisions', 'english'] = 'multilingual'


def _vector_model_snapshot() -> dict:
    from personai.memory import embeddings as memory_embeddings, local_embeddings
    raw = memory_embeddings.load_settings()
    has_cred = memory_embeddings.has_remote_api_key()
    base_url = str(raw.get('remoteBaseUrl') or '')
    model_name = str(raw.get('model') or '')
    is_local_model = model_name == local_embeddings.API_MODEL

    if not raw.get('embeddingEnabled'):
        mode = 'off'
    elif is_local_model:
        mode = 'local'
    else:
        mode = 'remote'

    # Seamless migration from legacy provider-referenced remote embedding config
    if not base_url and raw.get('providerId') and not is_local_model:
        providers = settings_store.load_provider_settings().providers
        legacy = next((p for p in providers if p.get('id') == raw['providerId']), None)
        if legacy:
            base_url = str(legacy.get('baseUrl') or '')
            has_cred = has_cred or bool(legacy.get('apiKey') or legacy.get('apiKeyStored'))

    if is_local_model:
        model_name = ''

    payload = {
        'mode': mode,
        'baseUrl': base_url,
        'model': model_name,
        'hasCredential': has_cred,
        'vectorBackend': raw['vectorBackend'],
        'similarityThreshold': raw['similarityThreshold'],
    }
    rev = admin_store.revision([payload, raw.get('embeddingEnabled'), raw.get('providerId')])
    return {
        'revision': rev,
        **payload,
        'status': memory_embeddings.status_text(),
        'memory': memory_embeddings.diagnostics(),
        'localEmbedding': {
            'ready': local_embeddings.model_ready(),
            'model': local_embeddings.MODEL_NAME,
            'dimensions': local_embeddings.DIMENSIONS,
            'sizeMb': 33,
        },
    }


def _save_vector_model(body: VectorModelEdit) -> dict:
    from personai.common import event_bus
    from personai.memory import embeddings as memory_embeddings, local_embeddings
    from personai.services.local_embedding_service import ensure_local_provider, get_local_embedding_service

    with settings_store._settings_lock:
        current = _vector_model_snapshot()
        if current['revision'] != body.revision:
            raise admin_store.EditConflict('向量模型配置已变化，请刷新后重试。')

        prior = memory_embeddings.load_settings()
        if body.mode == 'local':
            pid = ensure_local_provider()
            memory_embeddings.save_settings(
                embedding_enabled=True,
                provider_id=pid,
                remote_base_url=prior.get('remoteBaseUrl', ''),
                model=local_embeddings.API_MODEL,
                vectorBackend=body.vectorBackend,
                similarityThreshold=float(body.similarityThreshold),
            )
        elif body.mode == 'remote':
            clean_url = memory_embeddings.normalize_embedding_url(body.baseUrl)
            clean_model = body.model.strip()
            if not clean_url or not clean_model:
                raise ValueError('请填写向量 API 地址与向量模型 ID')
            # If migrating from a legacy providerId without retyping the key, copy its stored key once
            if body.credential is None and not body.clearCredential and not memory_embeddings.has_remote_api_key():
                if prior.get('providerId'):
                    providers = settings_store.load_provider_settings().providers
                    legacy = next((p for p in providers if p.get('id') == prior['providerId']), None)
                    if legacy and legacy.get('apiKey'):
                        memory_embeddings.save_remote_api_key(str(legacy['apiKey']))
            memory_embeddings.save_remote_api_key(body.credential, clear=body.clearCredential)
            memory_embeddings.save_settings(
                embedding_enabled=True,
                provider_id='',
                remote_base_url=clean_url,
                model=clean_model,
                vectorBackend=body.vectorBackend,
                similarityThreshold=float(body.similarityThreshold),
            )
        else:
            keep_url = body.baseUrl.strip()
            if keep_url:
                keep_url = memory_embeddings.normalize_embedding_url(keep_url)
            else:
                keep_url = prior.get('remoteBaseUrl', '')
            keep_model = body.model.strip() or (
                '' if prior.get('model') == local_embeddings.API_MODEL else prior.get('model', '')
            )
            if body.credential is not None or body.clearCredential:
                memory_embeddings.save_remote_api_key(body.credential, clear=body.clearCredential)
            memory_embeddings.save_settings(
                embedding_enabled=False,
                provider_id='',
                remote_base_url=keep_url,
                model=keep_model,
                vectorBackend=body.vectorBackend,
                similarityThreshold=float(body.similarityThreshold),
            )
        event_bus.publish('admin.settings_changed', {'section': 'recall'}, source='admin')

    get_local_embedding_service().restart()
    return _vector_model_snapshot()


def _probe_vector_model(body: VectorModelProbe) -> dict:
    from personai.memory import embeddings as memory_embeddings, local_embeddings
    from personai.services.local_embedding_service import (
        configuration as local_cfg_fn,
        ensure_local_provider,
        get_local_embedding_service,
    )

    if body.mode == 'local':
        if not local_embeddings.model_ready():
            raise ValueError('本地向量模型尚未下载，请先点击安装')
        pid = ensure_local_provider()
        svc = get_local_embedding_service()
        svc.start(require_selected=False)
        local_cfg = local_cfg_fn(require_selected=False, provider_id=pid)
        if local_cfg is None:
            raise ValueError('本地向量服务配置不可用')
        # Give worker a brief moment to open socket if just launched
        import time
        import httpx
        for _ in range(25):
            try:
                with httpx.Client(trust_env=False, timeout=0.4) as client:
                    res = client.get(local_cfg.origin + '/health', headers={'Authorization': 'Bearer ' + local_cfg.token})
                    if res.is_success:
                        break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        target = memory_embeddings.EmbeddingConfig(
            pid,
            '本地向量 BGE-small',
            local_cfg.origin + '/v1',
            local_cfg.token,
            local_embeddings.API_MODEL,
        )
    else:
        clean_url = memory_embeddings.normalize_embedding_url(body.baseUrl)
        clean_model = body.model.strip()
        if not clean_url or not clean_model:
            raise ValueError('请先填写向量 API 地址与向量模型 ID')
        api_key = body.credential.strip() if body.credential and body.credential.strip() else memory_embeddings.load_remote_api_key()
        target = memory_embeddings.EmbeddingConfig(
            'standalone-embedding',
            '远程向量服务',
            clean_url,
            api_key,
            clean_model,
        )
    result = memory_embeddings.probe_config(target)
    return {
        'ok': True,
        **result,
        'message': f"连接正常 · {result['dimensions']} 维向量（相关句相似度 {result['related']} / 无关句 {result['unrelated']}）",
    }


def _decision_model_snapshot() -> dict:
    import socket
    from personai.providers import decision

    cfg = decision.load_decision_config()
    has_cred = decision.has_remote_api_key()
    engine = decision.get_engine()
    payload = {
        'mode': cfg['mode'],
        'baseUrl': cfg['remoteBaseUrl'],
        'model': cfg['remoteModel'],
        'protocol': cfg['remoteProtocol'],
        'hasCredential': has_cred,
        'localModel': cfg['model'],
    }
    rev = admin_store.revision([payload, cfg['enabled']])
    return {
        'revision': rev,
        **payload,
        'status': decision.status_text(),
        'configurationHost': socket.gethostname(),
        'localDecision': {
            'available': decision.available(),
            'loaded': engine.loaded,
            'error': engine.load_error or '',
        },
    }


def _save_decision_model(body: DecisionModelEdit) -> dict:
    from personai.common import event_bus
    from personai.providers import decision

    with settings_store._settings_lock:
        current = _decision_model_snapshot()
        if current['revision'] != body.revision:
            raise admin_store.EditConflict('决策模型配置已变化，请刷新后重试。')
        prior = decision.load_decision_config()
        if body.mode == 'remote':
            clean_url = decision.normalize_decision_url(body.baseUrl)
            clean_model = body.model.strip()
            if not clean_url or not clean_model:
                raise ValueError('请填写决策 API 地址与模型 ID')
            decision.save_remote_api_key(body.credential, clear=body.clearCredential)
            decision.save_decision_settings(
                mode='remote',
                remote_base_url=clean_url,
                remote_model=clean_model,
                remote_protocol=body.protocol,
                local_model=body.localModel,
            )
        else:
            keep_url = body.baseUrl.strip()
            keep_url = decision.normalize_decision_url(keep_url) if keep_url else prior['remoteBaseUrl']
            keep_model = body.model.strip() or prior['remoteModel']
            keep_proto = body.protocol or prior['remoteProtocol']
            if body.credential is not None or body.clearCredential:
                decision.save_remote_api_key(body.credential, clear=body.clearCredential)
            decision.save_decision_settings(
                mode=body.mode,
                remote_base_url=keep_url,
                remote_model=keep_model,
                remote_protocol=keep_proto,
                local_model=body.localModel,
            )
        event_bus.publish('admin.settings_changed', {'section': 'decision'}, source='admin')
    return _decision_model_snapshot()


def _probe_decision_model(body: DecisionModelProbe) -> dict:
    import json
    import re
    import time
    import httpx
    from personai.providers import decision
    from personai.providers.model_config import ModelConfig
    from personai.providers.provider_protocols import ProviderHTTPError, ProviderResponseError
    from personai.services.model_access import get_model_service

    started = time.perf_counter()
    if body.mode == 'local':
        if body.localModel != decision.load_decision_config()['model']:
            return {'ok': False, 'message': '请先保存模型规格，再测试服务端 Laya。'}
        if not decision.available():
            return {
                'ok': False,
                'message': '服务端尚未安装 laya / PyTorch，请安装依赖或选择其他使用方式。',
            }
        answers = decision.get_engine().decide(
            {'recent_group_chat': ['[群友A]: 最近有没有什么好看的动画或好玩的新游戏推荐？', '[群友B]: 同求推荐！']},
            {'chime': {'type': 'noul', 'instructions': '群友正在聊角色喜欢的动画和游戏并求推荐，判断角色是否想自然插话'}},
            scene='decision_probe',
            force=True,
        )
        ans = (answers or {}).get('chime') if isinstance(answers, dict) else None
        if not isinstance(ans, dict) or not isinstance(ans.get('noul'), (int, float)):
            return {
                'ok': False,
                'message': decision.get_engine().load_error or '本地 Laya 决策模型未返回有效结果',
            }
        ms = round((time.perf_counter() - started) * 1000)
        return {
            'ok': True,
            'message': f"本地 Laya 决策模型正常 · 试判插话意愿 {float(ans['noul']):.0%}（耗时 {ms} ms）",
        }

    clean_url = decision.normalize_decision_url(body.baseUrl)
    clean_model = body.model.strip()
    if not clean_url or not clean_model:
        raise ValueError('请先填写决策 API 地址与模型 ID')
    api_key = ''
    if not body.clearCredential:
        api_key = body.credential.strip() if body.credential and body.credential.strip() else decision.load_remote_api_key()

    if body.protocol == 'decisions':
        try:
            answers, served = decision.decide_remote(
                '群友A：周末荒了，大家有没有好看的动画新番或新游戏推荐？\n群友B：同求推荐！',
                {
                    'chime': {
                        'type': 'noul',
                        'instructions': '角色设定喜欢动画、游戏与数码技术。群友正在求动画和游戏推荐，判断角色此刻是否适合自然插话？',
                    }
                },
                base_url=clean_url,
                model=clean_model,
                api_key=api_key,
                scene='decision_probe',
                timeout=20.0,
            )
        except httpx.TimeoutException:
            return {'ok': False, 'message': '连接或决策网关响应超时（最多等待 20 秒），请检查地址与网络后重试。'}
        except ProviderHTTPError as exc:
            detail = str(exc).split('；', 1)[-1] if '；' in str(exc) else '请检查网关 API Key、模型 ID 与权限。'
            hint = '（当前未填写网关 API Key）' if exc.status_code in (401, 403) and not api_key else ''
            proto_tip = '（若该地址并非 /v1/decisions 决策网关，请在「接口协议」切换为兼容对话接口）' if exc.status_code == 404 else ''
            return {'ok': False, 'message': f'服务返回 HTTP {exc.status_code}：{detail}{hint}{proto_tip}'}
        except httpx.HTTPStatusError as exc:
            return {'ok': False, 'message': f'服务返回 HTTP {exc.response.status_code}，请检查网关地址、API Key 与模型 ID。'}
        except httpx.RequestError:
            return {'ok': False, 'message': '无法连接到该决策网关地址，请检查 Base URL 与网络。'}
        except ValueError as exc:
            return {'ok': False, 'message': str(exc)}
        except (json.JSONDecodeError, UnicodeError, TypeError, KeyError, AttributeError, IndexError):
            return {'ok': False, 'message': '服务未返回标准 /v1/decisions JSON 响应，请检查网关地址（例如 https://emrank.tech/v1）与接口协议。'}

        ans = (answers or {}).get('chime') if isinstance(answers, dict) else None
        prob = ans.get('noul') if isinstance(ans, dict) else None
        if not isinstance(prob, (int, float)):
            return {'ok': False, 'message': '决策网关已连通，但未返回 noul 概率值，请确认所选模型支持 noul 决策类型。'}
        ms = round((time.perf_counter() - started) * 1000)
        return {
            'ok': True,
            'message': f"连接正常 · /v1/decisions 耗时 {ms} ms · 试判插话意愿 {float(prob):.1%}（模型 {served}）",
        }

    target = ModelConfig(
        base_url=clean_url,
        api_key=api_key,
        model=clean_model,
        temperature=0.1,
        provider_id='standalone-decision',
        provider_name='独立决策模型',
        protocol=body.protocol,
        supports_tools=False,
    )
    try:
        reply = get_model_service().complete_chat(
            [
                {
                    'role': 'system',
                    'content': '你是群聊插话决策裁判。只输出一行 JSON：{"chime": true, "reason": "简短契机"} 或 {"chime": false, "reason": "简短原因"}。',
                },
                {
                    'role': 'user',
                    'content': '角色设定：喜欢动画、游戏与数码技术。\n最近群聊：\n[群友A]: 周末荒了，有没有好看的新番推荐？',
                },
            ],
            config=target,
            max_tokens=1024,
            timeout=30.0,
            retries=0,
            tools=None,
            tool_choice=None,
        )
    except httpx.TimeoutException:
        return {'ok': False, 'message': '连接或模型响应超时（最多等待 30 秒），请检查 API 地址与网络后重试。'}
    except ProviderHTTPError as exc:
        detail = str(exc).split('；', 1)[-1] if '；' in str(exc) else '请检查密钥、模型 ID 与账户额度。'
        hint = '（当前未填写 API Key）' if exc.status_code in (401, 403) and not api_key else ''
        return {'ok': False, 'message': f'服务返回 HTTP {exc.status_code}：{detail}{hint}'}
    except httpx.HTTPStatusError as exc:
        return {'ok': False, 'message': f'服务返回 HTTP {exc.response.status_code}，请检查地址、密钥与模型 ID。'}
    except httpx.RequestError:
        loopback_hint = '（云服务器容器内 127.0.0.1 指向容器自身，无法访问你本地电脑的 Ollama）' if '127.0.0.1' in clean_url or 'localhost' in clean_url else ''
        return {'ok': False, 'message': f'无法连接到该 API 地址，请检查地址与网络{loopback_hint}。'}
    except ProviderResponseError as exc:
        messages = {
            'output_limit': '服务已响应，但思考内容占满输出上限；建议换用非深度思考的轻量模型（如 Qwen2.5-7B / glm-4-flash）。',
            'reasoning_only': '服务已响应，但只返回了思考过程而无最终 JSON；建议换用普通对话小模型。',
            'empty_content': '服务已响应，但返回内容为空，请检查模型状态。',
            'content_filtered': '测试回复被服务端内容过滤拦截。',
            'protocol_mismatch': '返回格式与所选接口协议不匹配，请核对「接口协议」和 Base URL。',
            'invalid_response': '服务未返回有效 API 响应（可能填成了网页地址），请检查 Base URL。',
            'incomplete_response': '服务报告本次生成未完成，请稍后重试。',
            'upstream_error': '上游模型服务返回错误状态，请检查模型名与账户额度。',
        }
        return {'ok': False, 'message': messages.get(exc.code, '模型响应异常，请检查服务商状态。')}
    except RuntimeError as exc:
        status = re.match(r'Provider request failed: (\d{3})\b', str(exc))
        if status:
            return {'ok': False, 'message': f'服务返回 HTTP {status[1]}，请检查 API Key、模型名称与账户额度。'}
        return {'ok': False, 'message': '模型请求未能完成，请检查接口地址或稍后重试。'}
    except (json.JSONDecodeError, UnicodeError, TypeError, KeyError, AttributeError, IndexError):
        return {'ok': False, 'message': '服务响应格式不兼容（可能不是标准 API 接口），请检查 Base URL 与接口协议。'}

    ms = round((time.perf_counter() - started) * 1000)
    response_text = (reply or '').strip()
    if not response_text:
        return {'ok': False, 'message': '服务返回了空回复，请检查该模型是否支持对话。'}
    # Accept JSON surrounded by a code fence or prose, as group decisions do.
    start, end = response_text.find('{'), response_text.rfind('}')
    try:
        result = json.loads(response_text[start:end + 1])
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict) or not isinstance(result.get('chime'), bool):
        return {'ok': False, 'message': '服务已连通，但未返回有效的插话判断，请检查模型是否支持 JSON 格式回复。'}
    verdict = '适合插话' if result['chime'] else '暂不插话'
    return {
        'ok': True,
        'message': f'连接正常 · 耗时 {ms} ms · 测试判断为{verdict}',
    }


class UpgradeSource(Input):
    path: str = Field(min_length=1, max_length=4000)


class Action(Input):
    action: Literal['pack.toggle',
        'skill.toggle', 'skill.save', 'skill.delete', 'skill.import_folder',
        'plugin.install', 'plugin.import_mcp', 'plugin.enable', 'plugin.disable', 'plugin.uninstall', 'plugin.trust',
        'plugin.link_dev', 'plugin.reload', 'plugin.upgrade_local',
        'official.install', 'official.install_file', 'official.uninstall', 'official.delete_data',
        'recall.import', 'recall.index', 'recall.probe', 'recall.download_local', 'provider.probe', 'speech.probe',
        'speech.model_download', 'speech.preview', 'speech.cancel']
    id: str = Field(default='', max_length=200)
    revision: str = Field(default='', max_length=64)
    generation: str = Field(default='', max_length=32)
    path: str = Field(default='', max_length=4000)
    name: str = Field(default='', max_length=200)
    description: str = Field(default='', max_length=600)
    text: str = Field(default='', max_length=96000)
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
    if kind == 'packs':
        from personai.plugins.pack_loader import list_pack_summaries
        rows = [asdict(p) for p in list_pack_summaries()]
    elif kind == 'skills':
        from personai.prompts.skill_loader import list_skill_summaries, skills_dir
        rows = [asdict(s) for s in list_skill_summaries()]
        return {
            'items': rows,
            'skillsDir': str(skills_dir()),
            'revision': admin_store.revision(rows),
        }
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
    elif kind == 'plugin-inventory':
        from personai.plugins.manager import get_plugin_manager
        from personai.services.plugin_host_service import get_application_plugins
        app_plugins = get_application_plugins()
        mcp_items = []
        for item in get_plugin_manager().list_plugins():
            manifest = item.get('manifest') or {}
            runtime = manifest.get('runtime') or {}
            mcp_items.append({
                'id': item.get('id', ''),
                'name': manifest.get('name', item.get('id', '')),
                'version': manifest.get('version', ''),
                'description': manifest.get('description', ''),
                'runtimeKind': runtime.get('kind', 'python-stdio'),
                'transport': runtime.get('transport', ''),
                'enabled': bool(item.get('enabled')),
                'connected': bool(item.get('connected')),
                'devLink': bool(item.get('devLink')),
                'trustPolicy': item.get('trustPolicy', 'ask'),
                'toolCount': len(item.get('tools') or []),
                'tools': [t.get('name', '') for t in (item.get('tools') or [])],
                'skillCount': int(item.get('skillCount') or 0),
                'error': str(item.get('error') or ''),
            })
        return {
            'core': app_plugins.core_inventory(),
            'official': app_plugins.official_packages().get('items', []),
            'mcp': mcp_items,
        }
    elif kind == 'diagnostics':
        from personai.common.diagnostics import load_runtime_diagnostics
        from personai.services.agent_api_service import get_agent_api_service
        from personai.services.plugin_host_service import get_application_plugins
        plugins = get_application_plugins()
        return {**load_runtime_diagnostics(), 'agentApi': get_agent_api_service().status(),
                'pluginCards': plugins.plugin_cards(), 'health': plugins.health.snapshot(),
                'memory': plugins.memory_status(),
                'optionalPlugins': plugins.plugins_status()}
    else:
        raise ValueError('未知管理页面')
    return {'items': rows, 'revision': admin_store.revision(rows)}


def _official_action(action, body, should_stop):
    """Install catalog-verified official packages; changes need a restart."""
    from personai.plugins.official import OfficialPackageError
    from personai.services.plugin_host_service import get_application_plugins
    try:
        if action == 'official.install':
            result = get_application_plugins().install_official(body.id, should_stop=should_stop)
        elif action == 'official.install_file':
            result = get_application_plugins().install_official_file(Path(body.path))
        elif action == 'official.uninstall':
            result = get_application_plugins().uninstall_official(body.id)
        else:
            removed = get_application_plugins().delete_official_data(body.id)['removed']
            return {'message': '已删除插件数据：' + ('、'.join(removed) if removed else '没有可删除的文件'),
                    'removed': removed}
    except InterruptedError as exc:
        raise JobCancelled(str(exc)) from None
    except OfficialPackageError as exc:
        raise ValueError(str(exc)) from None
    verb = '已卸载' if action == 'official.uninstall' else '已安装'
    return {'message': f'{verb}，重启 PersonAI 后生效。', **result}


def perform(body, should_stop=lambda: False):
    action = body.action
    if action in {'plugin.upgrade_local', 'plugin.enable', 'plugin.uninstall', 'plugin.trust', 'recall.import', 'recall.index',
                  'official.uninstall', 'official.delete_data'} and not body.confirmed:
        raise ValueError('请先确认该操作。')
    if action.startswith('official.'):
        return _official_action(action, body, should_stop)
    if action == 'pack.toggle':
        from personai.plugins import pack_loader
        with settings_store._settings_lock:
            admin_store.check_revision(resources('packs')['items'], body.revision)
            return asdict(pack_loader.set_pack_enabled(body.id, body.enabled))
    if action.startswith('skill.'):
        from personai.prompts import skill_loader
        with settings_store._settings_lock:
            if body.revision:
                admin_store.check_revision(resources('skills')['items'], body.revision)
            if action == 'skill.toggle':
                updated = skill_loader.set_skill_enabled(body.id, body.enabled)
                return {'message': f"技能「{updated.name}」已{'启用' if updated.enabled else '停用'}", 'skill': asdict(updated)}
            if action == 'skill.save':
                saved = skill_loader.save_skill_markdown(body.id, body.name, body.description, body.text)
                return {'message': f"技能「{saved.name}」已保存", 'skill': asdict(saved)}
            if action == 'skill.delete':
                if not skill_loader.remove_skill(body.id):
                    raise ValueError(f"未找到技能：{body.id}")
                return {'message': f"技能「{body.id}」已删除"}
            if action == 'skill.import_folder':
                if not body.path.strip():
                    raise ValueError('请提供本地技能文件夹路径')
                imported = skill_loader.import_skill_folder(Path(body.path.strip()))
                names = '、'.join(item.name for item in imported)
                return {'message': f"已导入 {len(imported)} 个技能：{names}", 'count': len(imported)}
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
        if action == 'plugin.upgrade_local':
            if not body.digest or not body.generation or not body.path.strip():
                raise ValueError('请重新预览插件升级。')
            result = manager.upgrade(body.id, Path(body.path), expected_generation=body.generation,
                                     expected_digest=body.digest, should_stop=should_stop)
            return {**result, 'message': '已升级到 ' + result['version'] + '，请核对并启用新版。'}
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
        from personai.memory import recall as conversation_memory, embeddings as memory_embeddings
        if action == 'recall.download_local':
            from personai.memory import local_embeddings
            from personai.services.local_embedding_service import ensure_local_provider, get_local_embedding_service
            manifest = local_embeddings.download_model()
            ensure_local_provider()
            get_local_embedding_service().restart()
            return {'message': '本地向量模型 BGE-small 已安装并就绪', **manifest}
        if action == 'recall.probe':
            return memory_embeddings.probe()
        recall_cfg = memory_embeddings.load_settings()
        if not recall_cfg['enabled'] or not recall_cfg['recordEnabled']:
            raise ValueError('请先开启过往对话保存与召回')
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
        ok, message = get_model_service().test_connection(ModelConfig(provider['baseUrl'], provider.get('apiKey', ''), provider['model'], provider.get('temperature', 0.7), protocol=provider.get('protocol', 'openai'), thinking_mode=provider.get('thinkingMode', 'default'), reasoning_effort=provider.get('reasoningEffort', 'default')))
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


def _is_loopback_request(request: Request) -> bool:
    if request.headers.get('x-forwarded-for') or request.headers.get('forwarded'):
        return False
    host = (request.client.host if request.client else '').strip().lower()
    if host in {'localhost', 'testclient'}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def register(router, success, operation, sanitizer):
    jobs = Jobs()

    @router.post('/config/open-file')
    def open_config_file(request: Request):
        from personai.agent.api import ApiProblem
        if not _is_loopback_request(request):
            raise ApiProblem(403, 'forbidden', '仅限本机访问时打开配置文件。')
        return success(request, operation(admin_config.open_config_file))

    @router.get('/version')
    def version_status(request: Request):
        from personai.admin import updates as admin_updates
        return success(request, admin_updates.status_snapshot())

    @router.post('/version/check')
    def check_version(body: VersionCheckInput, request: Request):
        from personai.admin import updates as admin_updates
        return success(request, admin_updates.check_latest_release(force=body.force))

    @router.post('/version/open-release')
    def open_version_release(body: OpenReleaseInput, request: Request):
        from personai.admin import updates as admin_updates
        from personai.agent.api import ApiProblem
        if not _is_loopback_request(request):
            raise ApiProblem(403, 'forbidden', '仅限本机访问时通过桌面浏览器打开下载页。')
        return success(request, operation(admin_updates.open_release_page, body.url or None))

    @router.post('/memories/markdown/open-file')
    def open_memory_file(request: Request):
        from personai.agent.api import ApiProblem
        from personai.memory import markdown_memory
        if not _is_loopback_request(request):
            raise ApiProblem(403, 'forbidden', '仅限本机访问时打开记忆文件。')
        def _open():
            path = markdown_memory.ensure_file()
            try:
                admin_config._launch_editor(path)
            except OSError as exc:
                raise ValueError(f'无法打开 MEMORY.md：{exc}') from None
            return {'opened': True, 'path': str(path)}
        return success(request, operation(_open))

    @router.post('/memories/instructions/open-file')
    def open_instruction_file(body: OpenInstructionFile, request: Request):
        from personai.agent.api import ApiProblem
        from personai.prompts import workspace_instructions
        if not _is_loopback_request(request):
            raise ApiProblem(403, 'forbidden', '仅限本机访问时打开项目指令文件。')
        def _open():
            path = workspace_instructions.resolve_openable_instruction_path(body.path)
            try:
                admin_config._launch_editor(path)
            except OSError as exc:
                raise ValueError(f'无法打开指令文件：{exc}') from None
            return {'opened': True, 'path': str(path)}
        return success(request, operation(_open))

    @router.get('/models/reasoning')
    def model_reasoning(request: Request, protocol: str = 'openai', model: str = ''):
        from personai.providers.reasoning import capabilities
        return success(request, capabilities(protocol, model))

    @router.get('/privacy/applications')
    def privacy_applications(request: Request):
        from personai.admin.privacy import applications
        return success(request, operation(applications))

    @router.get('/privacy/foreground')
    def privacy_foreground(request: Request):
        from personai.admin.privacy import foreground_application
        return success(request, operation(foreground_application))

    @router.get('/privacy/status')
    def privacy_status(request: Request):
        from personai.admin.privacy import capture_status
        return success(request, operation(capture_status))

    @router.get('/vector-model')
    def get_vector_model(request: Request):
        return success(request, operation(_vector_model_snapshot))

    @router.put('/vector-model')
    def save_vector_model(body: VectorModelEdit, request: Request):
        return success(request, operation(_save_vector_model, body))

    @router.post('/vector-model/probe')
    def probe_vector_model(body: VectorModelProbe, request: Request):
        return success(request, sanitizer(operation(_probe_vector_model, body)))

    @router.get('/decision-model')
    def get_decision_model(request: Request):
        return success(request, sanitizer(operation(_decision_model_snapshot)))

    @router.put('/decision-model')
    def save_decision_model(body: DecisionModelEdit, request: Request):
        return success(request, sanitizer(operation(_save_decision_model, body)))

    @router.post('/decision-model/probe')
    def probe_decision_model(body: DecisionModelProbe, request: Request):
        return success(request, sanitizer(operation(_probe_decision_model, body)))

    @router.get('/config/{section}')
    def config(section: str, request: Request):
        return success(request, operation(admin_config.snapshot, section))

    @router.put('/config/{section}')
    def save_config(section: str, body: ConfigEdit, request: Request):
        return success(request, operation(admin_config.save, section, body.revision, body.values))

    @router.get('/resources/{kind}')
    def list_resources(kind: str, request: Request):
        return success(request, sanitizer(operation(resources, kind)))

    @router.get('/plugins/{plugin_id}/page')
    def plugin_page(plugin_id: str, request: Request):
        from personai.agent.api import ApiProblem
        from personai.plugins.manager import get_plugin_manager
        from personai.plugins.package import PluginError
        try:
            result = get_plugin_manager().admin_page_status(plugin_id)
        except PluginError as exc:
            raise ApiProblem(422, 'invalid_request', str(exc)) from None
        return success(request, result)

    @router.post('/plugins/{plugin_id}/upgrade-preview')
    def preview_upgrade(plugin_id: str, body: UpgradeSource, request: Request):
        from personai.plugins.manager import get_plugin_manager
        from personai.plugins.package import PluginError
        try:
            result = get_plugin_manager().preview_local_upgrade(plugin_id, Path(body.path))
        except (PluginError, OSError) as exc:
            from personai.agent.api import ApiProblem
            raise ApiProblem(422, 'invalid_package', str(exc)) from None
        return success(request, result)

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

    @router.post('/skills/import')
    async def import_skill_zip(request: Request):
        import asyncio
        import tempfile
        from personai.agent.api import ApiProblem
        from personai.prompts import skill_loader

        total = 0
        with tempfile.TemporaryDirectory(prefix='personai-skill-upload-') as directory:
            archive_path = Path(directory) / 'skill.zip'
            with archive_path.open('wb') as stream:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > skill_loader.MAX_SKILL_ARCHIVE_BYTES:
                        raise ApiProblem(413, 'request_too_large', '技能压缩包不能超过 16 MB')
                    await asyncio.to_thread(stream.write, chunk)
            if not total:
                raise ApiProblem(422, 'invalid_request', '请选择包含 SKILL.md 的 ZIP 压缩包。')

            def _do_import():
                with settings_store._settings_lock:
                    imported = skill_loader.import_skill_archive(archive_path)
                    return {
                        'message': f"已成功导入 {len(imported)} 个技能：{'、'.join(s.name for s in imported)}",
                        'imported': [asdict(s) for s in imported],
                        **resources('skills'),
                    }

            result = await asyncio.to_thread(operation, _do_import)
        return success(request, sanitizer(result))

    @router.post('/actions')
    def action(body: Action, request: Request):
        # Cancellation and fast local skill edits complete immediately without job polling.
        if body.action in {'plugin.disable', 'plugin.trust', 'speech.cancel', 'skill.toggle', 'skill.save', 'skill.delete'}:
            return success(request, {'state': 'completed', 'result': sanitizer(operation(perform, body))})
        return success(request, operation(jobs.start, lambda stop: perform(body, stop), sanitizer,
                                          cancel_on_return=body.action not in {'plugin.upgrade_local', 'official.install'}))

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
