"""Manual consistent backup export; runtime state and caches are excluded."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from typing import Iterable
import zipfile

from personai.config import ensure_personai_dir
from personai.common.log import get_logger
from personai.common.storage import json_transaction, replace_file
from personai.backups.archive import MANIFEST, EXCLUDED_DIRS, excluded, file_hash, sqlite_snapshot

_log = get_logger('data_manager')
DEFAULT_EXPORT_SKIP = frozenset({'logs', 'tts-cache', 'speech-models', 'live2d-models', *EXCLUDED_DIRS})


def _iter_export_files(root: Path, *, skip_names: frozenset[str]) -> Iterable[Path]:
    skip = {name.lower() for name in skip_names}
    for directory, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories if name.lower() not in skip
                          and not (Path(directory) / name).is_symlink()
                          and not (hasattr(Path(directory) / name, 'is_junction') and (Path(directory) / name).is_junction())]
        for name in files:
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if not path.is_symlink() and not excluded(rel) and not rel.endswith(('-wal', '-journal')):
                yield path


def export_backup(dest_zip: Path | str, *, include_local_models: bool = False,
                  include_logs: bool = False, include_tts_cache: bool = False) -> Path:
    root = ensure_personai_dir()
    dest = Path(dest_zip)
    if dest.suffix.lower() != '.zip':
        dest = dest.with_suffix('.zip')
    dest.parent.mkdir(parents=True, exist_ok=True)
    skip = set(DEFAULT_EXPORT_SKIP)
    for enabled, names in ((include_local_models, ('speech-models', 'live2d-models')),
                           (include_logs, ('logs',)), (include_tts_cache, ('tts-cache',))):
        if enabled:
            skip.difference_update(names)
    descriptor, filename = tempfile.mkstemp(prefix='.' + dest.name + '-', suffix='.tmp', dir=dest.parent)
    os.close(descriptor)
    temporary = Path(filename)
    try:
        with tempfile.TemporaryDirectory(prefix='personai-db-snapshot-') as snapshots:
            with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                manifest = {'format': 'personai-backup', 'version': 1,
                            'createdAt': datetime.now(timezone.utc).isoformat(), 'files': {}}
                for index, source in enumerate(_iter_export_files(root, skip_names=frozenset(skip))):
                    if source.resolve() in {dest.resolve(), temporary.resolve()}:
                        continue
                    rel = source.relative_to(root).as_posix()
                    with json_transaction(source):
                        copy = Path(snapshots) / str(index)
                        if source.suffix.lower() in {'.db', '.sqlite', '.sqlite3'}:
                            sqlite_snapshot(source, copy)
                        else:
                            # Read once so the hash and stored file always describe the same bytes.
                            import shutil
                            shutil.copyfile(source, copy)
                        manifest['files'][rel] = {'sha256': file_hash(copy), 'size': copy.stat().st_size}
                        zf.write(copy, arcname=rel)
                zf.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
        with temporary.open('r+b') as stream:
            os.fsync(stream.fileno())
        replace_file(temporary, dest)
    finally:
        temporary.unlink(missing_ok=True)
    _log.info('已导出备份 → %s', dest)
    return dest


def default_backup_filename() -> str:
    return 'personai-backup-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '.zip'
