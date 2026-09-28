from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from personai.backups import restore
from personai.config import atomic_write_json
from personai.data_manager import export_backup


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archives = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PERSONAI_DATA_DIR=str(self.root)))
        atomic_write_json(self.root / 'app-config.json', {'name': 'backup'})
        atomic_write_json(self.root / 'memory/long-term.json', {'note': 'remember'})

    def archive(self):
        return export_backup(self.archives / 'saved.zip')

    def test_export_captures_committed_wal_and_skips_runtime_token(self):
        (self.root / 'agent-api-token').write_text('never-restore-token')
        with closing(sqlite3.connect(self.root / 'sessions.db')) as connection:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.execute('CREATE TABLE notes (content TEXT)')
            connection.execute("INSERT INTO notes VALUES ('committed')")
            connection.commit()
            with zipfile.ZipFile(self.archive()) as archive:
                self.assertNotIn('agent-api-token', archive.namelist())
                self.assertNotIn('sessions.db-wal', archive.namelist())
                snapshot = self.archives / 'check.db'
                snapshot.write_bytes(archive.read('sessions.db'))
            with closing(sqlite3.connect(snapshot)) as snapshot_connection:
                self.assertEqual(snapshot_connection.execute('SELECT content FROM notes').fetchone()[0], 'committed')

    def test_preview_schedule_restart_and_repeat_preserve_current_data_until_restart(self):
        archive = self.archive()
        atomic_write_json(self.root / 'app-config.json', {'name': 'current', 'newer': True})
        (self.root / 'agent-api-token').write_text('current-token')
        (self.root / 'keep.txt').write_text('not in backup')
        plan = restore.preview(archive)
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'current')
        with self.assertRaises(ValueError):
            restore.schedule(plan['id'], False)
        restore.schedule(plan['id'], True)
        result = restore.apply_pending_restore()
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'backup')
        self.assertEqual((self.root / 'agent-api-token').read_text(), 'current-token')
        self.assertTrue((self.root / 'keep.txt').exists())
        self.assertEqual(restore.apply_pending_restore(), result)
        with zipfile.ZipFile(restore.rollback_archive()) as previous:
            self.assertEqual(json.loads(previous.read('app-config.json'))['name'], 'current')

    def test_write_failure_rolls_back_every_affected_file(self):
        archive = self.archive()
        atomic_write_json(self.root / 'app-config.json', {'name': 'current'})
        atomic_write_json(self.root / 'memory/long-term.json', {'note': 'current'})
        plan = restore.preview(archive)
        restore.schedule(plan['id'], True)
        actual = restore.atomic_write_bytes
        failed = False
        def fail_once(path, data):
            nonlocal failed
            if Path(path).name == 'long-term.json' and not failed:
                failed = True
                raise OSError('simulated write failure')
            return actual(path, data)
        with patch.object(restore, 'atomic_write_bytes', side_effect=fail_once):
            self.assertEqual(restore.apply_pending_restore()['state'], 'rolled_back')
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'current')
        self.assertEqual(json.loads((self.root / 'memory/long-term.json').read_text())['note'], 'current')

    def test_tampered_stage_cannot_be_scheduled(self):
        plan = restore.preview(self.archive())
        path = self.root / '_restore' / plan['id'] / 'files/app-config.json'
        path.write_text('{}')
        with self.assertRaises(ValueError):
            restore.schedule(plan['id'], True)

    def test_cancel_does_not_restore_on_startup(self):
        plan = restore.preview(self.archive())
        restore.schedule(plan['id'], True)
        restore.cancel(plan['id'])
        self.assertEqual(restore.apply_pending_restore()['state'], 'cancelled')

    def test_invalid_paths_duplicates_and_bad_json_are_rejected(self):
        for name in ('../outside.json', '/outside.json', 'C:/outside.json', 'a\\b.json', 'CON.json'):
            with self.subTest(name=name):
                archive = self.archives / 'bad.zip'
                with zipfile.ZipFile(archive, 'w') as zf:
                    zf.writestr('app-config.json', '{}')
                    zf.writestr(name, '{}')
                if name == 'a\\b.json':
                    # ZipInfo normalizes Windows separators while writing.
                    # Patch the two filename records to test an actual bad ZIP.
                    archive.write_bytes(archive.read_bytes().replace(b'a/b.json', b'a\\b.json'))
                with self.assertRaises(ValueError):
                    restore.preview(archive)
        archive = self.archives / 'bad-json.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('app-config.json', '{broken')
        with self.assertRaises(ValueError):
            restore.preview(archive)

    def test_legacy_archive_and_plugins_are_restored_disabled(self):
        archive = self.archives / 'legacy.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('app-config.json', '{}')
            zf.writestr('plugins/state.json', json.dumps({'schemaVersion': 1, 'plugins': {'x': {'enabled': True, 'tools': []}}}))
        plan = restore.preview(archive)
        self.assertTrue(plan['legacy'])
        restore.schedule(plan['id'], True)
        restore.apply_pending_restore()
        self.assertFalse(json.loads((self.root / 'plugins/state.json').read_text())['plugins']['x']['enabled'])

    def test_admin_upload_auth_preview_and_explicit_confirmation(self):
        from fastapi.testclient import TestClient
        from personai.agent.api import create_agent_api_app
        from personai.agent.host import AgentHost
        host = AgentHost()
        self.addCleanup(host.clear_runtime_bindings)
        client = self.enterContext(TestClient(create_agent_api_app(api_token='backup-tests-token-long-enough-123456', host=host)))
        headers = {'Authorization': 'Bearer backup-tests-token-long-enough-123456', 'Content-Type': 'application/zip'}
        data = self.archive().read_bytes()
        path = '/api/v1/admin/restore/preview'
        self.assertEqual(client.post(path, content=data).status_code, 401)
        response = client.post(path, content=data, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()['data']['id']
        path = f'/api/v1/admin/restore/{identifier}/schedule'
        self.assertEqual(client.post(path, json={'confirmed': False}, headers={'Authorization': headers['Authorization']}).status_code, 422)
        response = client.post(path, json={'confirmed': True}, headers={'Authorization': headers['Authorization']})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['state'], 'pending')

    def test_manifest_missing_changed_or_extra_file_is_rejected(self):
        source = self.archive()
        with zipfile.ZipFile(source) as zf:
            contents = {name: zf.read(name) for name in zf.namelist()}
        for variant in ('missing', 'changed', 'extra'):
            with self.subTest(variant=variant):
                changed = dict(contents)
                if variant == 'missing':
                    del changed['memory/long-term.json']
                elif variant == 'changed':
                    changed['app-config.json'] = changed['app-config.json'].replace(b'backup', b'tamper')
                else:
                    changed['unknown.json'] = b'{}'
                path = self.archives / (variant + '.zip')
                with zipfile.ZipFile(path, 'w') as zf:
                    for name, data in changed.items():
                        zf.writestr(name, data)
                with self.assertRaises(ValueError):
                    restore.preview(path)

    def test_case_duplicate_and_symbolic_link_are_rejected(self):
        import stat
        for variant in ('case', 'link'):
            with self.subTest(variant=variant):
                path = self.archives / 'unsafe.zip'
                with zipfile.ZipFile(path, 'w') as zf:
                    zf.writestr('app-config.json', '{}')
                    if variant == 'case':
                        zf.writestr('APP-CONFIG.JSON', '{}')
                    else:
                        info = zipfile.ZipInfo('link')
                        info.create_system = 3
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                        zf.writestr(info, '../outside')
                with self.assertRaises(ValueError):
                    restore.preview(path)

    def test_expanded_archive_limit_is_checked_before_extraction(self):
        archive = self.archive()
        with patch.object(restore, 'MAX_EXPANDED', 5), self.assertRaises(ValueError):
            restore.preview(archive)

    def test_interrupted_restore_rolls_back_on_next_startup_including_new_files(self):
        atomic_write_json(self.root / 'added.json', {'from': 'archive'})
        archive = self.archive()
        (self.root / 'added.json').unlink()
        atomic_write_json(self.root / 'app-config.json', {'name': 'current'})
        plan = restore.preview(archive)
        restore.schedule(plan['id'], True)
        actual = restore.atomic_write_bytes
        writes = []
        def crash(path, data):
            actual(path, data)
            writes.append(Path(path))
            raise SystemExit('simulated process termination after first write')
        with patch.object(restore, 'atomic_write_bytes', side_effect=crash):
            with self.assertRaises(SystemExit):
                restore.apply_pending_restore()
        self.assertEqual(restore.status()['state'], 'applying')
        self.assertEqual(len(writes), 1)
        self.assertEqual(restore.apply_pending_restore()['state'], 'rolled_back')
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'current')
        self.assertFalse((self.root / 'added.json').exists())

    def test_corrupt_rollback_archive_stops_recovery_without_deleting_current_files(self):
        plan = restore.preview(self.archive())
        restore.schedule(plan['id'], True)
        with patch.object(restore, 'atomic_write_bytes', side_effect=SystemExit('crash')):
            with self.assertRaises(SystemExit):
                restore.apply_pending_restore()
        previous = restore.rollback_archive()
        with zipfile.ZipFile(previous) as zf:
            data = {name: zf.read(name) for name in zf.namelist() if name != 'app-config.json'}
        with zipfile.ZipFile(previous, 'w') as zf:
            for name, value in data.items():
                zf.writestr(name, value)
        with self.assertRaises((ValueError, KeyError)):
            restore.apply_pending_restore()
        self.assertTrue((self.root / 'app-config.json').exists())
        self.assertEqual(restore.status()['state'], 'applying')

    def test_failed_export_preserves_previous_archive_and_active_data(self):
        path = self.archive()
        original = path.read_bytes()
        with patch('personai.data_manager.os.fsync', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                export_backup(path)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(list(path.parent.glob('*.tmp')))
        plan = restore.preview(path)
        restore.schedule(plan['id'], True)
        with patch('personai.data_manager.export_backup', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                restore.apply_pending_restore()
        self.assertEqual(restore.status()['state'], 'pending')
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'backup')

    def test_new_preview_and_cancel_remove_old_staged_files(self):
        archive = self.archive()
        first = restore.preview(archive)
        second = restore.preview(archive)
        self.assertFalse((self.root / '_restore' / first['id']).exists())
        self.assertTrue((self.root / '_restore' / second['id']).exists())
        restore.cancel(second['id'])
        self.assertFalse((self.root / '_restore' / second['id']).exists())

    def test_legacy_wal_archive_keeps_committed_rows(self):
        path = self.archives / 'legacy-wal.zip'
        with closing(sqlite3.connect(self.root / 'sessions.db')) as connection:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.execute('CREATE TABLE notes (content TEXT)')
            connection.execute("INSERT INTO notes VALUES ('from-wal')")
            connection.commit()
            with zipfile.ZipFile(path, 'w') as zf:
                zf.write(self.root / 'app-config.json', 'app-config.json')
                zf.write(self.root / 'sessions.db', 'sessions.db')
                zf.write(self.root / 'sessions.db-wal', 'sessions.db-wal')
        plan = restore.preview(path)
        self.assertNotIn('sessions.db-wal', plan['files'])
        restore.schedule(plan['id'], True)
        restore.apply_pending_restore()
        with closing(sqlite3.connect(self.root / 'sessions.db')) as connection:
            self.assertEqual(connection.execute('SELECT content FROM notes').fetchall(), [('from-wal',)])


    @unittest.skipUnless(os.name == 'nt', 'Windows case-insensitive restore paths')
    def test_mixed_case_plugin_state_is_disabled_and_rollback_matches_original_paths(self):
        atomic_write_json(self.root / 'plugins/state.json', {'plugins': {'x': {'enabled': True}}})
        original = (self.root / 'plugins/state.json').read_bytes()
        path = self.archives / 'mixed-case.zip'
        with zipfile.ZipFile(path, 'w') as zf:
            zf.writestr('APP-CONFIG.JSON', '{}')
            zf.writestr('Plugins/STATE.JSON', json.dumps({'plugins': {'x': {'enabled': True}}}))
        plan = restore.preview(path)
        staged = self.root / '_restore' / plan['id'] / 'files/Plugins/STATE.JSON'
        self.assertFalse(json.loads(staged.read_text())['plugins']['x']['enabled'])
        restore.schedule(plan['id'], True)
        actual = restore.atomic_write_bytes
        def crash(path, data):
            actual(path, data)
            raise SystemExit('crash after overwrite')
        with patch.object(restore, 'atomic_write_bytes', side_effect=crash):
            with self.assertRaises(SystemExit):
                restore.apply_pending_restore()
        self.assertEqual(restore.apply_pending_restore()['state'], 'rolled_back')
        self.assertEqual((self.root / 'plugins/state.json').read_bytes(), original)
        self.assertEqual(json.loads((self.root / 'app-config.json').read_text())['name'], 'backup')
