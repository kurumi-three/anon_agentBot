"""Cached PersonAI plugin catalog. Browsing never downloads or executes code."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from personai.admin import store as admin_store
from ..config import atomic_write_json, get_app_root, get_personai_dir
from .package import ID_RE, MAX_PACKAGE_BYTES, PluginError, inspect_package

_lock = threading.RLock()
MAX_CATALOG_BYTES = 1_000_000
FORMAT = 'personai-python-stdio-v1'


def _url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError('请输入有效的 HTTPS 地址。')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment or any(ord(c) < 33 for c in value)):
        raise ValueError('插件源和下载地址必须为不含账号密码或 fragment 的 HTTPS 地址。')
    return value


class _HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, limit: int, should_stop=lambda: False) -> bytes:
    """Size/time bounded HTTPS read; never forward admin credentials."""
    request = Request(_url(url), headers={'User-Agent': 'PersonAI-Plugin-Market/1'})
    started = time.monotonic()
    parts, size = [], 0
    try:
        with build_opener(_HTTPSRedirect()).open(request, timeout=15) as response:
            _url(response.geturl())
            while True:
                if should_stop():
                    raise PluginError('操作已取消。')
                if time.monotonic() - started > 60:
                    raise PluginError('下载超时，请稍后重试。')
                part = response.read1(min(65536, limit + 1 - size))
                if not part:
                    return b''.join(parts)
                parts.append(part)
                size += len(part)
                if size > limit:
                    raise PluginError('插件源或安装包超过大小限制。')
    except (URLError, TimeoutError, OSError) as exc:
        raise PluginError('无法下载插件源或安装包，请检查地址和网络后重试。') from exc


def parse_catalog(data: bytes) -> list[dict]:
    if len(data) > MAX_CATALOG_BYTES:
        raise ValueError('插件目录超过 1 MB。')
    try:
        raw = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ValueError('插件源必须返回 JSON 目录。') from exc
    if (not isinstance(raw, dict) or type(raw.get('schemaVersion')) is not int
            or raw['schemaVersion'] != 1 or not isinstance(raw.get('plugins'), list)
            or len(raw['plugins']) > 200):
        raise ValueError('插件源需采用 PersonAI 目录版本 1，至多 200 个插件。')
    rows, seen = [], set()
    for item in raw['plugins']:
        if not isinstance(item, dict):
            raise ValueError('插件目录条目无效。')
        row = {}
        for key, limit in (('id', 24), ('name', 80), ('version', 40), ('description', 1000),
                           ('author', 100), ('category', 40), ('format', 80), ('sha256', 64)):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f'插件目录字段 {key} 缺失或过长。')
            row[key] = value
        if (not ID_RE.fullmatch(row['id']) or row['id'] in seen
                or not re.fullmatch('[a-f0-9]{64}', row['sha256'])):
            raise ValueError('插件目录 ID 重复、格式无效或缺少 SHA-256 校验值。')
        seen.add(row['id'])
        permissions = item.get('permissions')
        if (not isinstance(permissions, list) or len(permissions) > 8
                or any(not isinstance(p, str) or not p.strip() or len(p) > 200 for p in permissions)):
            raise ValueError('插件目录需列出权限用途说明（至多 8 项）。')
        row.update(permissions=permissions, downloadUrl=_url(item.get('downloadUrl')),
                   homepage=_url(item['homepage']) if item.get('homepage') else '',
                   compatible=row['format'] == FORMAT, builtin=False)
        rows.append(row)
    return rows


def _path() -> Path:
    return get_personai_dir() / 'plugins' / 'marketplace.json'


def _state() -> dict:
    path = _path()
    if not path.exists():
        return {'source': '', 'items': [], 'updatedAt': None}
    try:
        if path.stat().st_size > MAX_CATALOG_BYTES * 2:
            raise ValueError()
        raw = json.loads(path.read_text('utf-8'))
        source = _url(raw['source']) if raw['source'] else ''
        items = parse_catalog(json.dumps({'schemaVersion': 1, 'plugins': raw['items']}).encode())
        return {'source': source, 'items': items, 'updatedAt': raw['updatedAt']}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('插件源缓存损坏，请检查 plugins/marketplace.json。') from exc


def _bundled() -> dict:
    manifest, _, digest = inspect_package(get_app_root() / 'examples/plugins/text-utils')
    return {**{key: manifest[key] for key in ('id', 'name', 'version', 'description', 'permissions')},
            'author': 'PersonAI', 'category': '文本工具', 'format': FORMAT, 'sha256': digest,
            'homepage': '', 'downloadUrl': '', 'builtin': True, 'compatible': True}


def snapshot() -> dict:
    with _lock:
        state = _state()
        builtin = _bundled()
        # The bundled ID cannot be replaced by a remote entry.
        items = [builtin] + [r for r in state['items'] if r['id'] != builtin['id']]
        return {**state, 'items': items, 'revision': admin_store.revision({**state, 'builtin': builtin})}


def set_source(url: str, revision: str) -> dict:
    url = _url(url.strip()) if url.strip() else ''
    with _lock:
        if snapshot()['revision'] != revision:
            raise admin_store.EditConflict('插件源已变化，请刷新后再保存。')
        atomic_write_json(_path(), {'source': url, 'items': [], 'updatedAt': None})
    return {'message': '插件源已保存；点击“刷新目录”获取插件列表。' if url else '已恢复为内置目录。'}


def refresh(should_stop=lambda: False) -> dict:
    with _lock:
        state = _state()
    if not state['source']:
        return {'message': '内置目录已就绪。可在“插件源”中添加 PersonAI 兼容目录。'}
    items = parse_catalog(_download(state['source'], MAX_CATALOG_BYTES, should_stop))
    with _lock:
        if _state() != state:
            raise ValueError('插件源已发生变化，请重新刷新。')
        if should_stop():
            raise PluginError('操作已取消。')
        atomic_write_json(_path(), {**state, 'items': items, 'updatedAt': int(time.time())})
    return {'message': f'已更新目录，共 {len(items)} 个远程插件。'}


@contextmanager
def _reviewed_package(plugin_id: str, revision: str, should_stop):
    current = snapshot()
    if current['revision'] != revision:
        raise ValueError('目录已更新，请刷新后重新选择插件。')
    row = next((r for r in current['items'] if r['id'] == plugin_id), None)
    if row is None or not row['compatible']:
        raise ValueError('插件不存在或不兼容当前 PersonAI 插件协议。')
    with tempfile.TemporaryDirectory(prefix='personai-plugin-market-') as temporary:
        if should_stop():
            raise PluginError('操作已取消。')
        if row['builtin']:
            source = get_app_root() / 'examples/plugins/text-utils'
        else:
            package = _download(row['downloadUrl'], MAX_PACKAGE_BYTES, should_stop)
            if hashlib.sha256(package).hexdigest() != row['sha256']:
                raise PluginError('安装包 SHA-256 与目录不符，已停止操作。')
            source = Path(temporary) / 'plugin.zip'
            source.write_bytes(package)
        manifest, files, digest = inspect_package(source)
        if (manifest['id'] != row['id'] or manifest['version'] != row['version']
                or manifest['permissions'] != row['permissions']
                or (row['builtin'] and digest != row['sha256'])):
            raise PluginError('安装包身份、版本或权限与目录不符，已停止操作。')
        source_label = 'bundled:text-utils' if row['builtin'] else row['downloadUrl']
        market_source = 'bundled' if row['builtin'] else current['source']
        # Pass the inspected bytes forward, including for the bundled source.
        staged = Path(temporary) / 'reviewed'
        for name, content in files.items():
            destination = staged / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        if should_stop():
            raise PluginError('操作已取消。')
        if snapshot()['revision'] != revision:
            raise ValueError('目录已更新，请刷新后重新选择插件。')
        yield staged, source_label, market_source


def install(plugin_id: str, revision: str, should_stop=lambda: False) -> dict:
    from .manager import get_plugin_manager
    with _reviewed_package(plugin_id, revision, should_stop) as (source, label, market_source):
        result = get_plugin_manager().install(source, source_label=label, market_source=market_source)
    return {'message': '插件已安装，确认权限后可在“已安装”中启用。', 'plugin': result}


def upgrade(plugin_id: str, revision: str, *, expected_generation: str, should_stop=lambda: False) -> dict:
    from .manager import PluginUpgradeCancelled, get_plugin_manager

    if not expected_generation:
        raise ValueError('缺少已安装插件的授权代次，请刷新后重试。')
    try:
        with _reviewed_package(plugin_id, revision, should_stop) as (source, label, market_source):
            result = get_plugin_manager().upgrade(
                plugin_id, source, expected_generation=expected_generation,
                source_label=label, market_source=market_source, should_stop=should_stop,
            )
    except PluginError as exc:
        if should_stop() and str(exc) == '操作已取消。':
            raise PluginUpgradeCancelled('插件升级已取消。') from None
        raise
    if result['requiresConfirmation']:
        message = '插件已更新，请查看变更后重新确认启用。'
    elif result['enabled']:
        message = '插件已更新并恢复启用。'
    else:
        message = '插件已更新，当前为停用。'
    return {'message': message, **result}
