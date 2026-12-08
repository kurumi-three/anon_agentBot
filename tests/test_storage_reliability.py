from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personai.common import storage


class DurableStorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / 'settings.json'

    def tearDown(self):
        # Windows：文件日志句柄不松开就删不掉临时目录（WinError 32）
        from personai.common.log import close_file_handlers

        close_file_handlers()
        self._tmp.cleanup()

    def test_concurrent_updates_keep_all_fields_and_increments(self):
        storage.atomic_write_json(self.path, {'count': 0, 'futureField': {'keep': True}})
        def increment(_):
            storage.update_json(self.path, lambda data: data.update(count=data['count'] + 1))
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(increment, range(120)))
        self.assertEqual(json.loads(self.path.read_text()), {'count': 120, 'futureField': {'keep': True}})

    def test_failed_flush_or_replace_preserves_original_and_cleans_temp(self):
        storage.atomic_write_json(self.path, {'value': 'old'})
        for target in ('os.fsync', 'os.replace'):
            with self.subTest(target=target), patch('personai.common.storage.' + target, side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    storage.atomic_write_json(self.path, {'value': 'new'})
            self.assertEqual(json.loads(self.path.read_text())['value'], 'old')
            self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_transient_windows_sharing_violation_retries_without_deleting_target(self):
        storage.atomic_write_json(self.path, {'value': 'old'})
        error = PermissionError('sharing violation')
        error.winerror = 32
        real_replace = os.replace
        calls = []
        def replace(src, dst):
            calls.append(src)
            self.assertTrue(Path(dst).exists())
            if len(calls) < 3:
                raise error
            real_replace(src, dst)
        with patch('personai.common.storage.os.replace', side_effect=replace), patch('personai.common.storage.time.sleep'):
            storage.atomic_write_json(self.path, {'value': 'new'})
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads(self.path.read_text())['value'], 'new')

    def test_app_config_writers_share_read_modify_write_lock(self):
        self.enterContext(patch.dict(os.environ, PERSONAI_DATA_DIR=str(self.path.parent)))
        app = self.path.parent / 'app-config.json'
        storage.atomic_write_json(app, {'futureField': 'keep'})

        def set_flag(key: str, val: object) -> None:
            def mutate(cur: dict) -> None:
                cur[key] = val
            storage.update_json(app, mutate)

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(set_flag, 'flagA', True), pool.submit(set_flag, 'flagB', False)]
            for future in futures:
                future.result()
        value = json.loads(app.read_text())
        self.assertEqual(value['futureField'], 'keep')
        self.assertTrue(value['flagA'])
        self.assertFalse(value['flagB'])


class JsonReadCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'data.json'
        storage.invalidate_json_cache()
        self.addCleanup(storage.invalidate_json_cache)
        storage.atomic_write_json(self.path, {'nested': {'values': [1]}})

    def test_repeated_reads_read_file_once_and_return_independent_values(self):
        with patch.object(storage, '_CACHE_TTL_SECONDS', 60), patch.object(Path, 'read_text', autospec=True, side_effect=Path.read_text) as reads:
            first = storage.read_json(self.path)
            first['nested']['values'].append(2)
            for _ in range(20):
                self.assertEqual(storage.read_json(self.path), {'nested': {'values': [1]}})
            self.assertEqual(reads.call_count, 1)

    def test_write_external_replacement_and_delete_invalidate_cache(self):
        storage.read_json(self.path)
        storage.atomic_write_json(self.path, {'value': 1})
        self.assertEqual(storage.read_json(self.path), {'value': 1})
        old = self.path.stat()
        replacement = self.path.with_name('replacement.json')
        replacement.write_text('{"value": 2}', encoding='utf8')
        os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
        os.replace(replacement, self.path)
        self.assertEqual(storage.read_json(self.path), {'value': 2})
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            storage.read_json(self.path)
        self.path.write_text('{"value": 3}', encoding='utf8')
        self.assertEqual(storage.read_json(self.path), {'value': 3})

    def test_failed_reads_do_not_poison_recovery_or_defaults(self):
        storage.read_json(self.path)
        self.path.write_text('{broken', encoding='utf8')
        with self.assertRaises(json.JSONDecodeError):
            storage.read_json(self.path)
        self.path.write_text('{"recovered": true}', encoding='utf8')
        self.assertEqual(storage.read_json(self.path), {'recovered': True})

    def test_ttl_bounds_metadata_preserving_external_edits(self):
        with patch.object(storage, '_signature', return_value=(1, 2, 20, 3, 4)), patch.object(storage.time, 'monotonic', return_value=10):
            storage.read_json(self.path)
        self.path.write_text('{"external": true}', encoding='utf8')
        with patch.object(storage, '_signature', return_value=(1, 2, 20, 3, 4)), patch.object(storage.time, 'monotonic', return_value=12):
            self.assertEqual(storage.read_json(self.path), {'external': True})

    def test_concurrent_readers_share_one_file_read(self):
        with patch.object(storage, '_CACHE_TTL_SECONDS', 60), patch.object(Path, 'read_text', autospec=True, side_effect=Path.read_text) as reads:
            with ThreadPoolExecutor(max_workers=8) as pool:
                values = list(pool.map(lambda _: storage.read_json(self.path), range(20)))
            self.assertTrue(all(value == values[0] for value in values))
            self.assertEqual(reads.call_count, 1)
