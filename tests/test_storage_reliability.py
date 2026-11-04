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
        from personai.memory.facts import set_auto_memory_enabled
        from personai.memory.habits import set_enabled
        app = self.path.parent / 'app-config.json'
        storage.atomic_write_json(app, {'futureField': 'keep'})
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(set_auto_memory_enabled, False), pool.submit(set_enabled, False)]
            for future in futures:
                future.result()
        value = json.loads(app.read_text())
        self.assertEqual(value['futureField'], 'keep')
        self.assertFalse(value['autoMemoryEnabled'])
        self.assertFalse(value['conversationHabitsEnabled'])
