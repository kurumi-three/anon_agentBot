"""Management projections and explicit edits of existing PersonAI stores."""
from __future__ import annotations

import hashlib
import hmac
import json
import re

from personai.config import get_personai_dir
from personai.common import event_bus

class EditConflict(ValueError):
    pass


class ConfigFieldError(ValueError):
    def __init__(self, field, message):
        super().__init__(f"{field['label']}：{message}")
        self.key = field['key']


def revision(value) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    # A revision must survive service restarts so an open browser tab can
    # still save an unchanged document after the desktop app is restarted.
    return hashlib.sha256(data).hexdigest()


def check_revision(value, expected: str) -> None:
    if not hmac.compare_digest(revision(value), expected):
        raise EditConflict('内容已经变化，请刷新后重新编辑。')


def episode_rows(query, before, limit):
    from personai.memory import store as memory_store
    rows = memory_store.list_entries(query, before=before, limit=limit + 1)
    return {'items': [{'locator': {'turnId': r['turn_id']}, 'title': r['user_text'],
                      'text': r['assistant_text'], 'channel': r['channel'], 'scope': r['scope'],
                      'createdAt': r['created_at'], 'revision': revision([r['user_text'], r['assistant_text']])}
                     for r in rows[:limit]],
            'nextBefore': rows[limit - 1]['id'] if len(rows) > limit else None,
            'total': memory_store.count()}


def edit_episode(locator, expected, *, text=None, title=None, delete=False):
    from personai.memory import store as store
    from personai.common.tokenize import tokenize
    from personai.agent.tool_evidence import redact_text
    with store.connection(write=True) as conn:
        row = conn.execute('SELECT * FROM episodes WHERE turn_id=?', (locator['turnId'],)).fetchone()
        if row is None:
            raise EditConflict('过往对话已删除，请刷新。')
        check_revision([row['user_text'], row['assistant_text']], expected)
        conn.execute('DELETE FROM episodes_fts WHERE rowid=?', (row['id'],))
        if delete:
            conn.execute('INSERT OR IGNORE INTO forgotten_turns VALUES(?)', (row['turn_id'],))
            conn.execute('DELETE FROM episodes WHERE id=?', (row['id'],))
        else:
            user, answer = redact_text(title, limit=4000), redact_text(text, limit=6000)
            conn.execute('UPDATE episodes SET user_text=?,assistant_text=?,revision=revision+1,'
                         "vector_key='',vector=NULL,dimensions=0 WHERE id=?", (user, answer, row['id']))
            conn.execute('INSERT INTO episodes_fts(rowid,user_terms,assistant_terms) VALUES(?,?,?)',
                         (row['id'], ' '.join(tokenize(user)), ' '.join(tokenize(answer))))
        store._invalidate_summaries(conn)


def logs(query, level, offset, limit, sanitize):
    """Read bounded tails of the four known rotated logs, newest first."""
    items = []
    truncated = False
    needle = query.strip().casefold()
    for suffix in ('', '.1', '.2', '.3'):
        path = get_personai_dir() / 'logs' / ('personai.common.log' + suffix)
        try:
            with path.open('rb') as stream:
                size = stream.seek(0, 2)
                start = max(0, size - 1_100_000)
                stream.seek(start)
                if start:
                    stream.readline()
                    truncated = True
                lines = stream.read(1_100_000).decode('utf-8', errors='replace').splitlines()
        except FileNotFoundError:
            continue
        entries = []
        last_level = 'INFO'
        for index, raw in enumerate(lines):
            match = re.match(r'^\d{2}-\d{2} \d{2}:\d{2}:\d{2} (DEBUG|INFO|WARNING|ERROR|CRITICAL)\b', raw)
            if match:
                last_level = match[1]
            safe = sanitize(raw)
            if (not level or level == last_level) and (not needle or needle in safe.casefold()):
                entries.append({'id': f'{path.name}:{index}', 'source': path.name,
                                'level': last_level, 'text': safe})
        items.extend(reversed(entries))
    return {'items': items[offset:offset + limit], 'total': len(items), 'truncated': truncated}


def _matched_list_pricing_cny(model_name: str) -> dict | None:
    """Return auto-matched list price in CNY / 1M tokens from bundled models.dev catalog, or None."""
    if not model_name or not str(model_name).strip():
        return None
    try:
        from personai.metrics import model_prices

        cost = model_prices.price_index().lookup(str(model_name))
        if not cost:
            return None
        rate, _learnt = model_prices.cny_per_usd()
        flat = model_prices.flat_price(cost, 0)
        return {
            'input': round(flat['input'] * rate, 4),
            'output': round(flat['output'] * rate, 4),
            'cachedInput': round(flat['cache_read'] * rate, 4),
        }
    except Exception:  # noqa: BLE001
        return None


def settings_snapshot():
    from personai.common.settings_store import load_provider_settings
    from personai.providers.model_config import context_window_value, detected_context_window, max_tokens_value
    from personai.metrics.usage_values import normalize_pricing, price_rate_value
    settings = load_provider_settings()
    cfg = settings.app_config
    providers = [{key: p.get(key, default) for key, default in
                  (('id', ''), ('name', ''), ('baseUrl', ''), ('model', ''),
                   ('temperature', 0.7), ('enabled', True), ('protocol', 'openai'), ('thinkingMode', 'default'), ('reasoningEffort', 'default'), ('supportsTools', True), ('supportsImages', False), ('codingModel', False))} |
                 {'hasCredential': bool(p.get('apiKey') or p.get('apiKeyStored')),
                  'contextWindow': context_window_value(p.get('contextWindow')),
                  'maxTokens': max_tokens_value(p.get('maxTokens')),
                  'detectedContextWindow': detected_context_window(p),
                  'priceRate': price_rate_value(p.get('priceRate')),
                  'pricing': normalize_pricing(p.get('pricing')),
                  'matchedPricing': _matched_list_pricing_cny(str(p.get('model') or '')),
                  'hasBalanceToken': bool(p.get('balanceToken')),
                  'balanceUserId': str(p.get('balanceUserId') or '')}
                 for p in settings.providers]
    return {'revision': revision([cfg, settings.providers]), 'providers': providers,
            'selectedProviderId': settings.selected_provider_id or ''}


def chat_models_snapshot():
    """Small, credential-free projection for desktop model pickers."""
    from personai.common import settings_store as store
    from personai.providers.model_config import is_non_chat_model
    import os

    with store._settings_lock:
        settings = store.load_provider_settings()
        enabled = [
            p for p in settings.providers
            if p.get('enabled', True) and not is_non_chat_model(p.get('model', ''), p.get('name', ''))
        ]
        def _choice(item: dict) -> dict:
            win = item.get('contextWindow') or item.get('detectedContextWindow')
            out: dict = {key: str(item.get(key) or '') for key in ('id', 'name', 'model')}
            if isinstance(win, int) and win > 0:
                out['contextWindow'] = win
            return out

        choices = [_choice(p) for p in enabled if p.get('id') and p.get('baseUrl') and p.get('model')]
        active = next((p for p in enabled if p.get('id') == settings.selected_provider_id), None)
        active = active or next(iter(enabled), None)
        current = None
        if active and active.get('baseUrl') and active.get('model'):
            current = _choice(active)
        elif os.environ.get('AI_MODEL') and not is_non_chat_model(os.environ['AI_MODEL']):
            current = {'id': '', 'name': '环境变量', 'model': os.environ['AI_MODEL']}
        return {'revision': revision([settings.app_config, settings.providers]),
                'selectedProviderId': current['id'] if current else '',
                'current': current, 'choices': choices}


def select_chat_model(provider_id: str, expected: str):
    """Change only the default selection under the same lock as full settings edits."""
    from personai.common import settings_store as store
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], expected)
        allowed = {p['id'] for p in chat_models_snapshot()['choices']}
        if not provider_id or provider_id not in allowed:
            raise ValueError('请选择已启用且配置完整的聊天模型；向量模型不能用于聊天。')
        if settings.selected_provider_id != provider_id:
            settings.app_config['selectedProviderId'] = provider_id
            # A quick selection must never rewrite provider records or credentials.
            store.save_app_config(settings.app_config)
            event_bus.publish('admin.settings_changed', {'section': 'models'}, source='desktop')
        return chat_models_snapshot()


def save_settings(body):
    from personai.common import settings_store as store
    from personai.providers.model_config import is_non_chat_model
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], body.revision)
        if body.selectedProviderId and not any(p['id'] == body.selectedProviderId and p.get('enabled', True)
                                              for p in settings.providers):
            raise ValueError('请选择已启用的模型。')
        if any(p.get('id') == body.selectedProviderId
               and is_non_chat_model(p.get('model', ''), p.get('name', ''))
               for p in settings.providers):
            raise ValueError('向量/重排等被动模型仅用于后台记忆检索，不能设为默认对话模型。')
        settings.selected_provider_id = body.selectedProviderId or None
        store.save_provider_settings(settings)
        event_bus.publish('admin.settings_changed', {'section': 'models'}, source='admin')
        return settings_snapshot()


def fallback_snapshot():
    """Decision 0018: the ordered fallback list, what each entry is, and rests."""
    from personai.common import settings_store as store
    from personai.providers import fallback
    from personai.providers.model_config import is_non_chat_model
    with store._settings_lock:
        settings = store.load_provider_settings()
        chosen = fallback.load_settings(settings.app_config)
        usable = {p['id'] for p in settings.providers if p.get('id') and p.get('enabled', True)
                  and p.get('baseUrl') and p.get('model')
                  and not is_non_chat_model(p.get('model', ''), p.get('name', ''))}
        return {'revision': revision([settings.app_config, settings.providers]),
                'enabled': chosen['enabled'], 'providers': chosen['providers'],
                'unusable': [pid for pid in chosen['providers'] if pid not in usable],
                'limit': fallback.MAX_FALLBACKS, 'rests': fallback.rests().snapshot()}


def save_fallback(body):
    from personai.common import settings_store as store
    from personai.providers import fallback
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], body.revision)
        allowed = {p['id'] for p in chat_models_snapshot()['choices']}
        ids = list(dict.fromkeys(body.providers))
        if len(ids) > fallback.MAX_FALLBACKS:
            raise ValueError(f'备用模型最多 {fallback.MAX_FALLBACKS} 个。')
        if any(pid not in allowed for pid in ids):
            raise ValueError('备用模型只能选择已启用且配置完整的聊天模型。')
        # 0020: the list is the switch; a stored "enabled" is no longer written.
        settings.app_config['modelFallback'] = {'providers': ids}
        store.save_app_config(settings.app_config)
        event_bus.publish('admin.settings_changed', {'section': 'models'}, source='admin')
    return fallback_snapshot()


def lift_fallback_rest(provider_id: str):
    from personai.providers import fallback
    fallback.rests().lift(provider_id)
    return fallback_snapshot()


def save_provider(body):
    from personai.common import settings_store as store
    from personai.providers.model_config import context_window_scope
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], body.revision)
        if body.id:
            provider = next((p for p in settings.providers if p.get('id') == body.id), None)
            if provider is None:
                raise EditConflict('模型已删除，请刷新。')
        else:
            provider = {'id': store.new_provider_id()}
            settings.providers.append(provider)
        prior_scope = context_window_scope(provider)
        credential_changed = body.credential is not None and body.credential != provider.get('apiKey', '')
        provider.update(name=body.name, baseUrl=store.normalize_base_url(body.baseUrl),
                        model=body.model, temperature=body.temperature, enabled=body.enabled, protocol=body.protocol, thinkingMode=body.thinkingMode)
        if 'reasoningEffort' in body.model_fields_set:
            from personai.providers.reasoning import supports
            if not supports(body.protocol, body.model, body.reasoningEffort):
                raise ValueError('当前模型不支持此思考强度')
            provider['reasoningEffort'] = body.reasoningEffort
        elif context_window_scope(provider) != prior_scope:
            from personai.providers.reasoning import supports
            if not supports(body.protocol, body.model, provider.get('reasoningEffort', 'default')):
                provider['reasoningEffort'] = 'default'
        if 'codingModel' in body.model_fields_set:
            provider['codingModel'] = body.codingModel
        # Older clients omit capabilities; keep an existing declaration on edit.
        if 'supportsTools' in body.model_fields_set or 'supportsTools' not in provider:
            provider['supportsTools'] = body.supportsTools
        if 'supportsImages' in body.model_fields_set or 'supportsImages' not in provider:
            provider['supportsImages'] = body.supportsImages
        # 0016: same rule for the context window. An explicit null clears it.
        if 'contextWindow' in body.model_fields_set:
            if body.contextWindow is None:
                provider.pop('contextWindow', None)
            else:
                provider['contextWindow'] = body.contextWindow
        if 'maxTokens' in body.model_fields_set:
            if body.maxTokens is None:
                provider.pop('maxTokens', None)
            else:
                provider['maxTokens'] = body.maxTokens
        scope = context_window_scope(provider)
        if 'detectedContextWindow' in body.model_fields_set:
            if body.detectedContextWindow is None:
                provider.pop('detectedContextWindow', None)
            else:
                provider['detectedContextWindow'] = {**scope, 'tokens': body.detectedContextWindow}
        elif scope != prior_scope or credential_changed:
            provider.pop('detectedContextWindow', None)
        # Same rule for prices: an older client leaves them as they are.
        if 'priceRate' in body.model_fields_set:
            if body.priceRate is None or body.priceRate == 1:
                provider.pop('priceRate', None)
            else:
                provider['priceRate'] = body.priceRate
        if 'pricing' in body.model_fields_set:
            if body.pricing is None:
                provider.pop('pricing', None)
            else:
                provider['pricing'] = body.pricing.model_dump(exclude_none=True)
        if body.balanceToken is not None:
            provider['balanceToken'] = body.balanceToken.strip()
        if body.balanceUserId is not None:
            if body.balanceUserId:
                provider['balanceUserId'] = body.balanceUserId
            else:
                provider.pop('balanceUserId', None)
        if body.credential is not None:
            provider['apiKey'] = body.credential
            provider['apiKeyStored'] = bool(body.credential)
        store.save_provider_settings(settings)
        from personai.providers.balances import forget_balances
        forget_balances()
        event_bus.publish('admin.settings_changed', {'section': 'models'}, source='admin')
        return settings_snapshot()


def delete_provider(provider_id, expected):
    from personai.common import settings_store as store
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], expected)
        settings.providers = [p for p in settings.providers if p.get('id') != provider_id]
        if settings.selected_provider_id == provider_id:
            settings.selected_provider_id = None
        store.save_provider_settings(settings)
        event_bus.publish('admin.settings_changed', {'section': 'models'}, source='admin')
        return settings_snapshot()
