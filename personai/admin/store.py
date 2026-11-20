"""Management projections and explicit edits of existing PersonAI stores."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone

from personai.config import atomic_write_json, get_personai_dir, load_app_config
from personai.common import event_bus

class EditConflict(ValueError):
    pass


def revision(value) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    # A revision must survive service restarts so an open browser tab can
    # still save an unchanged document after the desktop app is restarted.
    return hashlib.sha256(data).hexdigest()


def check_revision(value, expected: str) -> None:
    if not hmac.compare_digest(revision(value), expected):
        raise EditConflict('内容已经变化，请刷新后重新编辑。')


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def fact_rows():
    from personai.memory import facts as memory
    with memory._save_lock:
        return _fact_rows(memory.load_memory())


def _fact_rows(mem):
    from personai.memory import facts as memory, fact_policy
    rows = []
    for bucket, label, kind in memory._BUCKET_META:
        data = mem.get(bucket, {})
        scopes = memory._migrate_project_context(data) if bucket == 'projectContext' else {'': data}
        for scope, entries in scopes.items():
            pairs = enumerate(entries) if isinstance(entries, list) else entries.items()
            for key, raw in pairs:
                item = raw if isinstance(raw, dict) else {'value': raw}
                title = str(key)
                text = str(item.get('value', ''))
                if bucket == 'knowledgeBase':
                    title, text = str(item.get('question', '')), str(item.get('solution', ''))
                elif bucket == 'emotionStates':
                    title, text = str(item.get('note') or ''), str(item.get('state', ''))
                elif bucket == 'importantDates':
                    text = str(item.get('date', ''))
                locator = {'bucket': bucket, 'key': key, 'scope': scope}
                rows.append({'locator': locator, 'label': label, 'title': title, 'text': text,
                             'revision': revision([locator, raw]),
                             'policyHint': fact_policy.assess(bucket, str(key), item, datetime.now(timezone.utc))['hint']})
    return rows


def edit_fact(locator, expected, *, text=None, title=None, delete=False):
    from personai.memory import facts as memory
    with memory._save_lock:
        mem = memory.load_memory()
        rows = _fact_rows(mem)
        row = next((r for r in rows if r['locator'] == locator), None)
        if row is None or not hmac.compare_digest(row['revision'], expected):
            raise EditConflict('记忆已变化或已删除，请刷新。')
        bucket, key, scope = locator['bucket'], locator['key'], locator.get('scope', '')
        if bucket == 'projectContext':
            mem[bucket] = memory._migrate_project_context(mem[bucket])
            target = mem[bucket][scope]
        else:
            target = mem[bucket]
        if delete:
            del target[key]
        else:
            old = target[key]
            item = dict(old) if isinstance(old, dict) else {}
            if bucket == 'knowledgeBase':
                item.update(question=title or row['title'], solution=text)
            elif bucket == 'emotionStates':
                item.update(state=text, note=title or '')
            elif bucket == 'importantDates':
                item['date'] = text
            else:
                item.update(value=text, confidence=1.0, source='user_stated', timestamp=_stamp())
            from personai.memory import fact_policy
            # An explicit edit is new evidence. Date meaning is recomputed if the date changes.
            if bucket == 'importantDates' and isinstance(old, dict) and old.get('date') != text:
                item.pop('recurrence', None)
            item.update(source='user_stated', confidence=1.0)
            fact_policy.stamp(item, kind=fact_policy.kind_for_bucket(bucket), key=str(key),
                              timestamp=_stamp(), previous=old)
            target[key] = item
        atomic_write_json(memory._memory_path(), mem)


def habit_rows():
    from personai.memory import habits as habits
    with habits._save_lock:
        return [{'locator': {'key': key}, 'title': habits._DIMENSIONS.get(key, key),
                 'text': str(value.get('value', '')), 'active': bool(value.get('active')),
                 'revision': revision(value)} for key, value in habits.load_store()['habits'].items()]


def edit_habit(locator, expected, *, text=None, delete=False):
    from personai.memory import habits as habits
    with habits._save_lock:
        store = habits.load_store()
        key = locator['key']
        item = store['habits'].get(key)
        if item is None:
            raise EditConflict('习惯已删除，请刷新。')
        check_revision(item, expected)
        if delete:
            del store['habits'][key]
        else:
            # A direct user edit is authoritative, not weak inferred evidence.
            item.update(value=text, evidence=habits.MAX_EVIDENCE, active=True,
                        source='user_feedback', updatedAt=_stamp())
        atomic_write_json(habits._store_path(), store)


def episode_rows(query, before, limit):
    from personai.memory import store as memory_store, consolidation
    rows = memory_store.list_entries(query, before=before, limit=limit + 1)
    return {'items': [{'locator': {'turnId': r['turn_id']}, 'title': r['user_text'],
                      'text': r['assistant_text'], 'channel': r['channel'], 'scope': r['scope'],
                      'createdAt': r['created_at'], 'revision': revision([r['user_text'], r['assistant_text']])}
                     for r in rows[:limit]],
            'nextBefore': rows[limit - 1]['id'] if len(rows) > limit else None,
            'total': memory_store.count(), 'consolidation': consolidation.status()}


def edit_episode(locator, expected, *, text=None, title=None, delete=False):
    from personai.memory import store as store
    from personai.learning.study_index import tokenize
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


def settings_snapshot():
    from personai.common.settings_store import load_provider_settings
    from personai.providers.model_config import context_window_value, detected_context_window
    from personai.metrics.usage_values import normalize_pricing, price_rate_value
    settings = load_provider_settings()
    cfg = settings.app_config
    providers = [{key: p.get(key, default) for key, default in
                  (('id', ''), ('name', ''), ('baseUrl', ''), ('model', ''),
                   ('temperature', 0.7), ('enabled', True), ('protocol', 'openai'), ('thinkingMode', 'default'), ('supportsImages', False))} |
                 {'hasCredential': bool(p.get('apiKey') or p.get('apiKeyStored')),
                  'contextWindow': context_window_value(p.get('contextWindow')),
                  'detectedContextWindow': detected_context_window(p),
                  'priceRate': price_rate_value(p.get('priceRate')),
                  'pricing': normalize_pricing(p.get('pricing')),
                  'hasBalanceToken': bool(p.get('balanceToken')),
                  'balanceUserId': str(p.get('balanceUserId') or '')}
                 for p in settings.providers]
    return {'revision': revision([cfg, settings.providers]), 'providers': providers,
            'selectedProviderId': settings.selected_provider_id or '',
            'autoMemoryEnabled': cfg.get('autoMemoryEnabled', True) is True,
            'conversationHabitsEnabled': cfg.get('conversationHabitsEnabled', True) is True}


def chat_models_snapshot():
    """Small, credential-free projection for desktop model pickers."""
    from personai.common import settings_store as store
    from personai.memory.local_embeddings import API_MODEL as LOCAL_EMBEDDING_MODEL
    import os

    with store._settings_lock:
        settings = store.load_provider_settings()
        enabled = [p for p in settings.providers if p.get('enabled', True)]
        choices = [{key: str(p.get(key) or '') for key in ('id', 'name', 'model')}
                   for p in enabled if p.get('id') and p.get('baseUrl') and p.get('model')
                   and p.get('model') != LOCAL_EMBEDDING_MODEL]
        active = next((p for p in enabled if p.get('id') == settings.selected_provider_id), None)
        active = active or next(iter(enabled), None)
        current = None
        if active and active.get('baseUrl') and active.get('model'):
            current = {key: str(active.get(key) or '') for key in ('id', 'name', 'model')}
        elif os.environ.get('AI_MODEL'):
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
    with store._settings_lock:
        settings = store.load_provider_settings()
        check_revision([settings.app_config, settings.providers], body.revision)
        if body.selectedProviderId and not any(p['id'] == body.selectedProviderId and p.get('enabled', True)
                                              for p in settings.providers):
            raise ValueError('请选择已启用的模型。')
        from personai.memory.local_embeddings import API_MODEL as LOCAL_EMBEDDING_MODEL
        if any(p.get('id') == body.selectedProviderId and p.get('model') == LOCAL_EMBEDDING_MODEL
               for p in settings.providers):
            raise ValueError('这是本地向量模型，请在记忆设置中使用；默认聊天请选择聊天模型。')
        settings.selected_provider_id = body.selectedProviderId or None
        settings.app_config.update(autoMemoryEnabled=body.autoMemoryEnabled,
                                   conversationHabitsEnabled=body.conversationHabitsEnabled)
        store.save_provider_settings(settings)
        event_bus.publish('admin.settings_changed', {'section': 'models'}, source='admin')
        return settings_snapshot()


def fallback_snapshot():
    """Decision 0018: the ordered fallback list, what each entry is, and rests."""
    from personai.common import settings_store as store
    from personai.providers import fallback
    from personai.memory.local_embeddings import API_MODEL as LOCAL_EMBEDDING_MODEL
    with store._settings_lock:
        settings = store.load_provider_settings()
        chosen = fallback.load_settings(settings.app_config)
        usable = {p['id'] for p in settings.providers if p.get('id') and p.get('enabled', True)
                  and p.get('baseUrl') and p.get('model') and p.get('model') != LOCAL_EMBEDDING_MODEL}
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
        # Older clients omit capabilities; keep an existing declaration on edit.
        if 'supportsImages' in body.model_fields_set or 'supportsImages' not in provider:
            provider['supportsImages'] = body.supportsImages
        # 0016: same rule for the context window. An explicit null clears it.
        if 'contextWindow' in body.model_fields_set:
            if body.contextWindow is None:
                provider.pop('contextWindow', None)
            else:
                provider['contextWindow'] = body.contextWindow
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
