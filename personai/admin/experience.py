"""Read-only model checks and scoped memory previews for the management UI."""
from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager

import httpx

from personai.admin import store as admin_store
from personai.agent import sessions as agent_sessions
from personai.memory import recall as conversation_memory, embeddings as memory_embeddings, store as memory_store
from personai.common import settings_store
from personai.agent.tool_evidence import redact_text

_checks = threading.BoundedSemaphore(2)


@contextmanager
def _check_slot():
    if not _checks.acquire(blocking=False):
        raise ValueError('已有两个检查正在执行，请稍后再试。')
    try:
        yield
    finally:
        _checks.release()


def _model_config(body):
    from personai.providers.provider_client import ModelConfig
    url = settings_store.normalize_base_url(body.baseUrl)
    credential = body.credential or ''
    if body.id:
        with settings_store._settings_lock:
            if admin_store.settings_snapshot()['revision'] != body.revision:
                raise admin_store.EditConflict('模型配置已变化，请刷新后重试。')
            provider = next((p for p in settings_store.load_provider_settings().providers if p['id'] == body.id), None)
            if provider is None:
                raise ValueError('模型服务已删除，请刷新。')
            if body.credential is None:
                if url != provider['baseUrl']:
                    raise ValueError('服务地址已改变，请重新填写 API Key 后测试；不会向新地址发送原密钥。')
                credential = provider.get('apiKey', '')
    return ModelConfig(url, credential, body.model.strip(), body.temperature, protocol=body.protocol, thinking_mode=body.thinkingMode)


def check_provider(body):
    from personai.providers.provider_client import complete_chat
    from personai.providers.provider_protocols import ProviderResponseError
    with _check_slot():
        config = _model_config(body)
        started = time.monotonic()
        try:
            if body.operation == 'models':
                from personai.providers.provider_protocols import request_headers
                headers = request_headers(config)
                # Bound response size and reject redirects so saved credentials
                # cannot be forwarded to a different origin by the endpoint.
                with httpx.stream('GET', config.base_url + '/models', headers=headers,
                                  timeout=10, follow_redirects=False) as response:
                    response.raise_for_status()
                    payload = bytearray()
                    for chunk in response.iter_bytes():
                        payload.extend(chunk)
                        if len(payload) > 1_000_000:
                            raise ValueError('模型列表过大，请手动填写模型名。')
                data = json.loads(payload)
                rows = data.get('data') if isinstance(data, dict) else None
                if not isinstance(rows, list):
                    raise ValueError('服务未返回兼容的模型列表，请手动填写模型名。')
                models = sorted({row['id'] for row in rows if isinstance(row, dict)
                                 and isinstance(row.get('id'), str) and 0 < len(row['id']) <= 200})[:1000]
                return {'ok': True, 'models': models, 'message': f'已读取 {len(models)} 个模型；列表不代表所有模型都支持聊天。'}
            if not config.model:
                raise ValueError('请先填写或选择要测试的模型。')
            # Uses fixed public text, records usage and never executes tools.
            answer = complete_chat([{'role': 'user', 'content': 'Reply with OK.'}],
                                   config=config, max_tokens=2048, timeout=60, retries=0)
            if not answer.strip():
                return {'ok': False, 'message': '服务返回了空回复，请检查模型是否支持聊天。'}
            return {'ok': True, 'message': f'连接成功，测试耗时 {time.monotonic() - started:.2f} 秒。'}
        except httpx.TimeoutException:
            return {'ok': False, 'message': '模型列表请求超时（10 秒），请检查地址与服务状态。' if body.operation == 'models'
                    else '连接或模型响应超时（测试最多等待 60 秒）；请检查网络或稍后重试。'}
        except httpx.HTTPStatusError as exc:
            return {'ok': False, 'message': f'服务返回 HTTP {exc.response.status_code}；请检查地址、密钥和接口支持。'}
        except httpx.RequestError:
            return {'ok': False, 'message': '无法连接服务，请检查地址与网络。'}
        except ProviderResponseError as exc:
            messages = {
                'output_limit': '服务已响应，但输出达到测试上限，尚未生成完整答案；这不代表协议不兼容。',
                'reasoning_only': '服务已响应，但只返回了推理内容，没有最终答案；请检查模型的推理设置。',
                'empty_content': '服务已响应，但最终答案为空；请检查模型状态或服务端输出设置。',
                'content_filtered': '服务已响应，但测试回复被服务端内容过滤。',
                'protocol_mismatch': '返回格式与所选协议不匹配，请同时核对模型协议和 Base URL。',
                'invalid_response': '服务未返回所选协议的有效响应结构，请检查 Base URL 是否为 API 地址。',
                'incomplete_response': '服务报告本次生成未完成，请检查模型状态后重试。',
                'incomplete_tool_calls': '服务返回了未完成的工具调用，测试未执行任何工具。',
                'upstream_error': '服务返回了错误或取消状态，请检查服务商状态和账户信息。',
            }
            return {'ok': False, 'message': messages.get(exc.code, '模型响应异常，请检查服务商状态。')}
        except RuntimeError as exc:
            # Upstream errors can echo request headers or secrets. Never return
            # their body (nor model output) from a connection check.
            status = re.match(r'Provider request failed: (\d{3})\b', str(exc))
            return {'ok': False, 'message': '服务返回 HTTP ' + status[1] + '，请检查密钥、模型和账户额度。'
                    if status else '模型请求未完成；仅凭此结果无法判断是否兼容，请检查服务状态或重试。'}
        except (json.JSONDecodeError, UnicodeError, TypeError, KeyError, AttributeError, IndexError):
            return {'ok': False, 'message': '服务响应格式不兼容，请手动填写模型名或检查接口。'}


def _profile(session_id):
    from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID
    session = agent_sessions.get_session(session_id)
    profile = (agent_sessions.get_harness_spec(session_id) or {}).get('conversation')
    if (not session or session.get('parent_session_id') or session.get('agent_target_id') != ASSISTANT_TARGET_ID
            or not isinstance(profile, dict) or profile.get('channel') not in {'desktop', 'qq'}):
        raise ValueError('请选择有效的桌面或 QQ 对话。')
    return session, profile


def recall_sessions():
    rows = []
    # Reuse the existing read transaction instead of repeatedly reopening the
    # archive (and checking its schema) for every conversation in the selector.
    with agent_sessions.read_snapshot():
        for session in agent_sessions.list_sessions(root_only=True, include_archived=True, limit=500):
            try:
                _, profile = _profile(session['id'])
            except ValueError:
                continue
            rows.append({'id': session['id'], 'title': redact_text(session.get('title') or '未命名对话', limit=200),
                         'channel': profile['channel'], 'updatedAt': session.get('updated_at', '')})
    return {'items': rows, 'semanticEnabled': memory_embeddings.configured() is not None,
            'status': memory_embeddings.status_text()}


def preview_recall(session_id, query):
    _, profile = _profile(session_id)
    with _check_slot(), conversation_memory.runtime_context(session_id, profile):
        # The exact production builder applies short-term exclusion, scope,
        # de-duplication, keyword/vector fusion, snippets and the prompt budget.
        context = conversation_memory.context_for_turn(query, session_id)
    items = [json.loads(line) for line in context.splitlines() if line.startswith('{')]
    return {'items': items, 'contextCharacters': len(context), 'status': memory_embeddings.status_text(),
            'message': '仅预览过往对话召回；事实、习惯和会话摘要不在此列表中。'}


def memory_source(turn_id):
    with memory_store.connection() as conn:
        row = conn.execute('SELECT * FROM episodes WHERE turn_id=?', (turn_id,)).fetchone() if conn else None
        episode = dict(row) if row else None
    if episode is None:
        raise ValueError('这条记忆已不存在，请刷新。')
    turn = agent_sessions.get_turn(turn_id)
    session = agent_sessions.get_session(episode['session_id'])
    available = bool(turn and session and turn['session_id'] == episode['session_id'])
    messages = []
    if available:
        for row in agent_sessions.list_turn_messages(turn_id):
            if row['role'] == 'user' and row['kind'] != 'interaction_response' or row['role'] == 'assistant' and row['kind'] == 'response':
                messages.append({'role': row['role'], 'text': redact_text(str(row['content']), limit=6000)})
        messages = messages[:30]
    return {'available': available, 'title': session.get('title') or '来源对话' if session else '原对话档案已清理',
            'createdAt': episode['created_at'], 'channel': episode['channel'], 'messages': messages,
            'memory': {'user': episode['user_text'], 'assistant': episode['assistant_text']}}
