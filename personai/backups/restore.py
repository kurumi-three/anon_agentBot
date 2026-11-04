"""Preview now, restore under the application instance lock on next startup."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import uuid
import zipfile

from personai.config import get_personai_dir
from personai.common.storage import atomic_write_bytes, atomic_write_json
from .archive import (MANIFEST, MAX_UPLOAD, MAX_EXPANDED, MAX_FILES, checked_target,
                      excluded, file_hash, regular_entry, safe_name, sqlite_snapshot)

_lock = threading.RLock()


def _root():
    return get_personai_dir().resolve()


def _control():
    return checked_target(_root(), '_restore')


def _plan_path(identifier):
    if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier):
        raise ValueError('无效的恢复编号')
    return checked_target(_root(), f'_restore/{identifier}/plan.json')


def _read(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def status():
    with _lock:
        return _read(_control() / 'status.json', {'state': 'none'})


def _save_status(value):
    atomic_write_json(_control() / 'status.json', value)
    return value


def preview(archive: Path):
    with _lock:
        previous = status()
        if previous.get('state') in {'pending', 'applying'}:
            raise ValueError('已有待恢复备份，请先取消或重新启动')
        if archive.stat().st_size > MAX_UPLOAD:
            raise ValueError('备份压缩包不能超过 256 MB')
        identifier = uuid.uuid4().hex
        folder = _plan_path(identifier).parent
        folder.mkdir(parents=True)
        files_root = folder / 'files'
        files_root.mkdir()
        try:
            with zipfile.ZipFile(archive) as zf:
                entries = zf.infolist()
                if len(entries) > MAX_FILES or sum(i.file_size for i in entries) > MAX_EXPANDED:
                    raise ValueError('备份文件数量或展开大小超出限制')
                manifest = None
                if MANIFEST in zf.namelist():
                    if zf.getinfo(MANIFEST).file_size > 4 * 1024 * 1024:
                        raise ValueError('备份清单过大')
                    manifest = json.loads(zf.read(MANIFEST))
                    if not isinstance(manifest, dict) or manifest.get('format') != 'personai-backup' or manifest.get('version') != 1:
                        raise ValueError('不支持此备份版本')
                if manifest is not None:
                    inventory = manifest.get('files')
                    if not isinstance(inventory, dict) or len(inventory) > MAX_FILES:
                        raise ValueError('备份清单格式错误')
                    archived = {safe_name(i.orig_filename): i.file_size for i in entries
                                if not i.is_dir() and i.filename != MANIFEST}
                    if set(inventory) != set(archived):
                        raise ValueError('备份清单与归档中的文件不一致')
                    for name, info in inventory.items():
                        if (not isinstance(info, dict) or type(info.get('size')) is not int
                                or info['size'] != archived[name]
                                or not isinstance(info.get('sha256'), str)
                                or not re.fullmatch('[a-f0-9]{64}', info['sha256'])):
                            raise ValueError('备份清单格式错误')
                seen, skipped, extracted = set(), [], []
                for info in entries:
                    name = safe_name(info.orig_filename)
                    key = name.casefold()
                    if key in seen or not regular_entry(info) or info.flag_bits & 1:
                        raise ValueError('备份包含重名、链接或加密条目')
                    seen.add(key)
                    if info.is_dir():
                        continue
                    if excluded(name) or name.split('/')[0].lower() in {'logs', 'tts-cache', 'speech-models', 'live2d-models'}:
                        skipped.append(name)
                        continue
                    target = checked_target(files_root, name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, target.open('wb') as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    if manifest:
                        expected = manifest.get('files', {}).get(name)
                        if not isinstance(expected, dict) or expected.get('sha256') != file_hash(target) or expected.get('size') != target.stat().st_size:
                            raise ValueError('备份文件校验失败')
                    extracted.append(name)
                if not manifest and not {'app-config.json', 'model-providers.json'}.intersection(n.casefold() for n in extracted):
                    raise ValueError('无法识别为 PersonAI 备份')
                # Convert archived WAL databases into standalone snapshots before restore.
                for name in list(extracted):
                    target = checked_target(files_root, name)
                    if name.lower().endswith(('.db', '.sqlite', '.sqlite3')):
                        with closing(sqlite3.connect(target)) as connection:
                            if connection.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                                raise ValueError('备份中的数据库检查失败')
                        snapshot = folder / (uuid.uuid4().hex + '.snapshot')
                        sqlite_snapshot(target, snapshot)
                        snapshot.replace(target)
                    elif name.lower().endswith('.json'):
                        value = json.loads(target.read_text(encoding='utf-8'))
                        if name.casefold() == 'app-config.json' and not isinstance(value, dict):
                            raise ValueError('应用配置格式错误')
                        if name.casefold() == 'model-providers.json' and not isinstance(value, (dict, list)):
                            raise ValueError('模型配置格式错误')
                        if name.casefold() == 'plugins/state.json':
                            for record in value.get('plugins', {}).values():
                                record.update(enabled=False, tools=[], generation=uuid.uuid4().hex)
                            atomic_write_json(target, value)
                names = [n for n in extracted if not n.lower().endswith(('-wal', '-journal'))]
                if not names:
                    raise ValueError('备份没有可恢复的数据')
                inventory = {n: {'sha256': file_hash(files_root / n), 'size': (files_root / n).stat().st_size} for n in names}
                plan = {'id': identifier, 'files': inventory, 'legacy': manifest is None}
                atomic_write_json(folder / 'plan.json', plan)
                result = {'state': 'preview', 'id': identifier, 'fileCount': len(names),
                          'bytes': sum(v['size'] for v in inventory.values()), 'files': names[:100],
                          'skippedCount': len(skipped), 'legacy': manifest is None,
                          'message': '确认后将在下次启动时覆盖同名数据；其他文件保留。插件恢复后需重新启用。'}
                if previous.get('rollbackId'):
                    result['rollbackId'] = previous['rollbackId']
                _save_status(result)
                _discard_stage(previous.get('id'))
                return result
        except Exception as exc:
            # Only remove this newly generated, checked staging directory.
            if folder.resolve().is_relative_to(_control().resolve()):
                shutil.rmtree(folder)
            if isinstance(exc, ValueError):
                raise
            raise ValueError('备份无法读取或内容检查失败') from exc


def _discard_stage(identifier):
    if not identifier:
        return
    try:
        folder = _plan_path(identifier).parent
        if folder.is_dir() and folder.resolve().is_relative_to(_control().resolve()):
            shutil.rmtree(folder)
    except (OSError, ValueError):
        # Cleanup cannot invalidate an already persisted replacement preview.
        from personai.common.log import get_logger
        get_logger('backup_restore').warning('旧的恢复预检目录未清理，可在退出后重试')


def _validate_plan(identifier):
    path = _plan_path(identifier)
    plan = _read(path)
    if not plan or plan.get('id') != identifier:
        raise ValueError('恢复预检已失效，请重新选择备份')
    if not isinstance(plan.get('files'), dict) or not 0 < len(plan['files']) <= MAX_FILES:
        raise ValueError('恢复清单格式错误')
    for name, info in plan['files'].items():
        if excluded(name) or name.lower().endswith(('-wal', '-journal')):
            raise ValueError('恢复清单包含运行文件')
        target = checked_target(path.parent / 'files', name)
        checked_target(_root(), name)
        if not target.is_file() or target.stat().st_size != info['size'] or file_hash(target) != info['sha256']:
            raise ValueError('待恢复文件发生变化，请重新预检')
    return plan


def schedule(identifier, confirmed=False):
    if confirmed is not True:
        raise ValueError('请确认覆盖同名数据并重启恢复')
    with _lock:
        current = status()
        if current.get('id') != identifier or current.get('state') not in {'preview', 'pending'}:
            raise ValueError('恢复预检已失效')
        _validate_plan(identifier)
        return _save_status({**current, 'state': 'pending', 'message': '已安排恢复。请退出并重新启动 PersonAI。'})


def cancel(identifier):
    with _lock:
        current = status()
        if current.get('id') != identifier or current.get('state') not in {'preview', 'pending'}:
            raise ValueError('此恢复操作不能取消')
        result = {**current, 'state': 'cancelled', 'message': '已取消恢复，现有数据未改变。'}
        _save_status(result)
        _discard_stage(identifier)
        return result


def rollback_archive():
    identifier = status().get('rollbackId', '')
    _plan_path(identifier)
    target = checked_target(_root(), f'backups/before-restore-{identifier}.zip')
    if not target.is_file():
        raise ValueError('没有可下载的恢复前备份')
    return target


def _remove_sqlite_sidecars(target):
    if target.suffix.lower() in {'.db', '.sqlite', '.sqlite3'}:
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = checked_target(_root(), target.relative_to(_root()).as_posix() + suffix)
            sidecar.unlink(missing_ok=True)


def _rollback(journal, identifier):
    if (journal.get('backup') != f'backups/before-restore-{identifier}.zip'
            or not isinstance(journal.get('files'), list)
            or not isinstance(journal.get('existing'), list)
            or not 0 < len(journal['files']) <= MAX_FILES
            or len(set(journal['files'])) != len(journal['files'])
            or not set(journal['existing']).issubset(journal['files'])):
        raise ValueError('恢复日志格式错误，停止回退')
    archive = checked_target(_root(), journal['backup'])
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read(MANIFEST))['files']
        stored_names = {n.casefold(): n for n in zf.namelist()}
        # Verify every old file before changing anything. Missing backup entries
        # must never be mistaken for newly created files and cause deletion.
        for name in journal['files']:
            checked_target(_root(), name)
            if excluded(name) or name.lower().endswith(('-wal', '-journal')):
                raise ValueError('恢复日志包含运行文件')
            if name in journal['existing']:
                import hashlib
                stored_name = stored_names[name.casefold()]
                content = zf.read(stored_name)
                expected = manifest[stored_name]
                if len(content) != expected['size'] or hashlib.sha256(content).hexdigest() != expected['sha256']:
                    raise ValueError('恢复前备份校验失败，停止回退')
        for name in journal['files']:
            target = checked_target(_root(), name)
            _remove_sqlite_sidecars(target)
            if name in journal['existing']:
                atomic_write_bytes(target, zf.read(stored_names[name.casefold()]))
            else:
                target.unlink(missing_ok=True)


def apply_pending_restore():
    """Call only after the instance lock, before Host/database/service startup."""
    with _lock:
        current = status()
        if current.get('state') not in {'pending', 'applying'}:
            return current
        identifier = current['id']
        journal_path = _plan_path(identifier).parent / 'journal.json'
        if current['state'] == 'applying':
            journal = _read(journal_path)
            if not journal:
                raise RuntimeError('恢复日志缺失，已停止启动以保护数据')
            _rollback(journal, identifier)
            return _save_status({'state': 'rolled_back', 'id': identifier, 'rollbackId': identifier,
                                 'message': '上次恢复中断，已恢复到操作前的数据。'})
        plan = _validate_plan(identifier)
        from personai.common.data_manager import export_backup
        backup_name = f'backups/before-restore-{identifier}.zip'
        export_backup(checked_target(_root(), backup_name))
        journal = {'backup': backup_name, 'files': list(plan['files']),
                   'existing': [n for n in plan['files'] if checked_target(_root(), n).is_file()]}
        atomic_write_json(journal_path, journal)
        _save_status({**current, 'state': 'applying', 'rollbackId': identifier})
        try:
            for name in plan['files']:
                target = checked_target(_root(), name)
                _remove_sqlite_sidecars(target)
                atomic_write_bytes(target, (_plan_path(identifier).parent / 'files' / name).read_bytes())
        except Exception:
            _rollback(journal, identifier)
            return _save_status({'state': 'rolled_back', 'id': identifier, 'rollbackId': identifier,
                                 'message': '恢复未完成，已回退到操作前的数据；可重新预检后再试。'})
        return _save_status({'state': 'completed', 'id': identifier, 'rollbackId': identifier,
                             'fileCount': len(plan['files']), 'message': '备份已恢复，恢复前的数据已另行备份。'})
