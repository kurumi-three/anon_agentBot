"""Optional OpenAI-compatible embeddings; disabled until explicitly configured.

No model download, tokenizer, CUDA runtime or external database is required.
All endpoints, including local ones, use the existing provider credential store.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import threading
import time
from pathlib import Path

from personai.providers.provider_transport import post as _post, RequestCancelled

from personai.config import get_personai_dir, load_json_guarded
from personai.common.storage import update_json
from personai.memory.store import normalized_vector
from personai.common.log import get_logger

_log = get_logger('memory_embeddings')
_lock = threading.Lock()
_cooldowns: dict[str, float] = {}
_status: dict[str, str] = {}


DEFAULTS = {
    'enabled': True, 'recordEnabled': True, 'summaryEnabled': True, 'embeddingEnabled': False,
    'providerId': '', 'remoteBaseUrl': '', 'model': '', 'vectorBackend': 'auto', 'similarityThreshold': .55,
    'summaryProviderId': '', 'summaryMinTurns': 6, 'summaryInputChars': 12000, 'summaryMaxChars': 2400,
}
_BOUNDS = {'summaryMinTurns': (2, 16), 'summaryInputChars': (2000, 32000),
           'summaryMaxChars': (400, 2400), 'similarityThreshold': (0, 1)}
_REMOTE_SECRET_ID = 'remote'


def _secret_store(root: Path | None = None):
    from personai.common.secret_store import ProviderSecretStore
    base = (root or get_personai_dir()) / 'memory' / 'embedding-secrets.json'
    return ProviderSecretStore(base, service='PersonAI embedding')


def has_remote_api_key(*, root: Path | None = None) -> bool:
    from personai.common.secret_store import SecretStoreError
    store = _secret_store(root)
    try:
        values, ids = store.load_all()
        return bool(values.get(_REMOTE_SECRET_ID)) or _REMOTE_SECRET_ID in ids
    except SecretStoreError:
        return _REMOTE_SECRET_ID in store.encrypted_ids()


def load_remote_api_key(*, root: Path | None = None) -> str:
    from personai.common.secret_store import SecretStoreError
    try:
        values, _ = _secret_store(root).load_all()
        return str(values.get(_REMOTE_SECRET_ID) or '')
    except SecretStoreError:
        return ''


def save_remote_api_key(credential: str | None, *, clear: bool = False) -> None:
    from personai.common.secret_store import SecretStoreError
    if credential is None and not clear:
        return
    store = _secret_store()
    next_val = '' if clear else str(credential or '').strip()
    if not store.available:
        if next_val:
            raise SecretStoreError('安全密钥存储不可用，无法保存向量接口密钥。')
        return
    store.update({_REMOTE_SECRET_ID: next_val}, valid_ids={_REMOTE_SECRET_ID}, preserve_ids=set())


def normalize_embedding_url(raw_url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit
    value = (raw_url or '').strip().rstrip('/')
    if not value:
        return ''
    if value.lower().endswith('/embeddings'):
        value = value[:-len('/embeddings')].rstrip('/')
    parsed = urlsplit(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise ValueError('向量 API 地址须以 http:// 或 https:// 开头')
    path = parsed.path.rstrip('/')
    if not path:
        path = '/v1'
    return urlunsplit((parsed.scheme, parsed.netloc, path, '', ''))


def load_settings(*, root=None) -> dict:
    import math
    raw = load_json_guarded((root or get_personai_dir()) / 'memory' / 'recall-config.json', {})
    raw = raw if isinstance(raw, dict) else {}
    result = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        if type(default) is bool:
            result[key] = value is True
        elif key in _BOUNDS:
            low, high = _BOUNDS[key]
            if type(value) in (int, float) and math.isfinite(value) and low <= value <= high:
                result[key] = int(value) if type(default) is int else value
        elif isinstance(value, str):
            result[key] = value
    if result['vectorBackend'] not in {'auto', 'exact'}:
        result['vectorBackend'] = 'auto'
    return result


def save_settings(*, enabled: bool | None = None, record_enabled: bool | None = None,
                  embedding_enabled: bool | None = None, provider_id: str | None = None,
                  remote_base_url: str | None = None, model: str | None = None, **options) -> None:
    import math
    current = load_settings()
    enabled = current['enabled'] if enabled is None else enabled
    record_enabled = current['recordEnabled'] if record_enabled is None else record_enabled
    embedding_enabled = current['embeddingEnabled'] if embedding_enabled is None else embedding_enabled
    provider_id = current['providerId'] if provider_id is None else provider_id
    remote_base_url = current['remoteBaseUrl'] if remote_base_url is None else normalize_embedding_url(remote_base_url)
    model = current['model'] if model is None else model
    if embedding_enabled and (not (provider_id.strip() or remote_base_url.strip()) or not model.strip()):
        raise ValueError('请填写向量 API 地址与 Embedding 模型名')
    if set(options) - set(DEFAULTS):
        raise ValueError('未知的记忆配置')
    for key, value in options.items():
        if key in _BOUNDS:
            low, high = _BOUNDS[key]
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError('记忆配置超出范围')
            if type(DEFAULTS[key]) is int and int(value) != value:
                raise ValueError('记忆配置必须为整数')
        elif type(value) is not type(DEFAULTS[key]):
            raise ValueError('记忆配置类型错误')
    if options.get('vectorBackend', 'auto') not in {'auto', 'exact'}:
        raise ValueError('未知的向量检索方式')
    updates = {'enabled': bool(enabled), 'recordEnabled': bool(record_enabled),
               'embeddingEnabled': bool(embedding_enabled), 'providerId': provider_id.strip(),
               'remoteBaseUrl': remote_base_url.strip()[:2000],
               'model': model.strip()[:200], **options}
    update_json(get_personai_dir() / 'memory' / 'recall-config.json', lambda cfg: cfg.update(updates))
    with _lock:
        _cooldowns.clear()
        _status.clear()


def diagnostics() -> dict:
    from . import store, vector_index
    settings = load_settings()
    config = configured(settings=settings)
    result = store.statistics(config.key if config else '')
    result['faissAvailable'] = vector_index.available()
    result['backend'] = 'faiss-hnsw' if result['faissAvailable'] and settings['vectorBackend'] == 'auto' else 'exact'
    return result


@dataclass(frozen=True)
class EmbeddingConfig:
    provider_id: str
    provider_name: str
    base_url: str
    api_key: str
    model: str

    @property
    def key(self):
        return hashlib.sha256(f'{self.provider_id}\n{self.base_url}\n{self.model}'.encode()).hexdigest()

    def __repr__(self):
        return f'EmbeddingConfig(provider_id={self.provider_id!r}, model={self.model!r})'


def configured(*, root=None, settings: dict | None = None) -> EmbeddingConfig | None:
    settings = load_settings(root=root) if settings is None else settings
    if not settings['enabled'] or not settings['embeddingEnabled']:
        return None


    # Runtime settings are owned by the current app; a stale background job must
    # never load credentials belonging to another data directory.
    if root is not None and Path(root).resolve() != get_personai_dir().resolve():
        return None
    from personai.memory.local_embeddings import API_MODEL as LOCAL_API_MODEL
    remote_url = str(settings.get('remoteBaseUrl') or '').rstrip('/')
    if remote_url and settings['model'] and settings['model'] != LOCAL_API_MODEL:
        return EmbeddingConfig(
            'standalone-embedding',
            '远程向量服务',
            remote_url,
            load_remote_api_key(root=root),
            settings['model'],
        )
    from personai.common.settings_store import load_provider_settings
    for provider in load_provider_settings().providers:
        if provider.get('id') == settings['providerId'] and provider.get('enabled', True):
            url = str(provider.get('baseUrl') or '').rstrip('/')
            if url and settings['model']:
                return EmbeddingConfig(settings['providerId'], str(provider.get('name') or ''),
                                       url, str(provider.get('apiKey') or ''), settings['model'])
    return None


def status_text() -> str:
    settings = load_settings()
    if not settings['recordEnabled'] and not settings['enabled']:
        return '过往对话的保存和召回已关闭。'
    if not settings['recordEnabled']:
        return '已停止保存新的过往对话；已有记忆仍可召回。'
    if not settings['enabled']:
        return '已停止召回过往对话；新的对话仍会保存。'
    if not settings['embeddingEnabled']:
        return '本地关键词检索已就绪；语义检索未开启。'
    config = configured(settings=settings)
    if config is None:
        return '向量接口配置不可用，继续使用本地关键词检索。'
    with _lock:
        return _status.get(config.key, '向量接口已配置；首次检索或建立索引时连接。')


def probe_config(config: EmbeddingConfig) -> dict:
    """Test an explicit EmbeddingConfig with fixed non-private samples."""
    with _lock:
        _cooldowns.pop(config.key, None)
    samples = ['我对花生过敏', '吃花生会让我过敏', '今天修好了电脑风扇']
    vectors = embed(samples, config)
    if not vectors:
        raise ValueError('无法连接向量接口，请检查 API 地址、密钥与模型 ID 是否正确')
    related = sum(x*y for x, y in zip(vectors[0], vectors[1]))
    unrelated = sum(x*y for x, y in zip(vectors[0], vectors[2]))
    return {'dimensions': len(vectors[0]), 'related': round(related, 3), 'unrelated': round(unrelated, 3),
            'signal': related > unrelated}


def probe() -> dict:
    """Explicit connection check with fixed non-private samples."""
    config = configured()
    if config is None:
        raise ValueError('请先保存并开启向量接口配置')
    return probe_config(config)


def embed(texts: list[str], config: EmbeddingConfig, *, query=False, session_id='', should_stop=lambda: False) -> list[list[float]] | None:
    if not texts:
        return []
    if should_stop():
        return None
    with _lock:
        if time.monotonic() < _cooldowns.get(config.key, 0):
            return None
    started = time.monotonic()
    try:
        headers = {'Content-Type': 'application/json'}
        if config.api_key:
            headers['Authorization'] = f'Bearer {config.api_key}'
        from personai.memory.local_embeddings import uses_local_model
        payload = {'model': config.model, 'input': [text[:8000] for text in texts[:16]], 'encoding_format': 'float'}
        if uses_local_model(config):
            payload['input_type'] = 'query' if query else 'passage'
        response = _post(config.base_url + '/embeddings', headers=headers,
            json=payload,
            timeout=3.0 if query else 8.0, should_stop=should_stop)
        response.raise_for_status()
        body = response.json()
        entries = body.get('data')
        if not isinstance(entries, list) or len(entries) != len(texts[:16]):
            raise ValueError('Invalid embedding count')
        indexed = {entry['index']: normalized_vector(entry['embedding']) for entry in entries}
        if set(indexed) != set(range(len(entries))):
            raise ValueError('Invalid embedding indices')
        vectors = [indexed[i] for i in range(len(entries))]
        if len({len(vector) for vector in vectors}) != 1:
            raise ValueError('Inconsistent embedding dimensions')
        from personai.metrics.usage import Usage, estimate_text_tokens, parse_usage, record
        measured = parse_usage(body.get('usage'))
        if measured is None:
            measured = Usage(prompt_tokens=sum(estimate_text_tokens(text[:8000]) for text in texts[:16]), estimated=True)
        record(measured, source='memory', session_id=session_id, provider_id=config.provider_id,
               provider_name=config.provider_name, model=config.model,
               latency_ms=(time.monotonic() - started) * 1000)
        with _lock:
            _status[config.key] = '语义检索可用；向量保存在本机。'
        return vectors
    except RequestCancelled:
        return None
    except Exception as exc:
        # Never include endpoint text, credentials, request contents or response
        # bodies in a status/log. A broken optional endpoint must not block chat.
        with _lock:
            _cooldowns[config.key] = time.monotonic() + 300
            _status[config.key] = '向量接口暂不可用，5 分钟内使用本地关键词检索；保存配置可重试。'
        _log.info('向量记忆接口失败，已回退本地检索（%s）', type(exc).__name__)
        return None
