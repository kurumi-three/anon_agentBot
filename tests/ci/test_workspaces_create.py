"""Workspace unification and creation tests (ensure_workspace / create_workspace)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class WorkspaceCreationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._data_dir = tempfile.TemporaryDirectory()
        self._parent_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._data_dir.cleanup)
        self.addCleanup(self._parent_dir.cleanup)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': self._data_dir.name}))

    def test_ensure_workspace_dedupes_and_switches_active(self) -> None:
        from personai.workspace import workspaces

        first = Path(self._parent_dir.name) / 'alpha'
        second = Path(self._parent_dir.name) / 'beta'
        first.mkdir()
        second.mkdir()

        a = workspaces.ensure_workspace(str(first), activate=True)
        b = workspaces.ensure_workspace(str(second), activate=True)
        self.assertEqual(workspaces.get_active()['id'], b['id'])

        # Calling ensure_workspace again on an existing folder reuses the entry and activates it.
        a_again = workspaces.ensure_workspace(str(first), activate=True)
        self.assertEqual(a_again['id'], a['id'])
        self.assertEqual(workspaces.get_active()['id'], a['id'])
        self.assertEqual(len(workspaces.list_workspaces()), 2)

    def test_create_workspace_creates_folder_validates_and_cleans_up_on_refusal(self) -> None:
        from personai.tools.policy import validate_workspace_root
        from personai.workspace import workspaces

        created = workspaces.create_workspace(
            'demo-notes',
            self._parent_dir.name,
            activate=True,
            validator=validate_workspace_root,
        )
        created_path = Path(created['path'])
        self.assertTrue(created_path.is_dir())
        self.assertEqual(created['name'], 'demo-notes')
        self.assertEqual(workspaces.get_active()['id'], created['id'])

        # Duplicate directory name is refused cleanly.
        with self.assertRaisesRegex(ValueError, '目录已存在'):
            workspaces.create_workspace('demo-notes', self._parent_dir.name, validator=validate_workspace_root)

        # Illegal names are rejected before creating anything on disk.
        for bad in ('', '   ', '..', 'a/b', 'bad:name', 'trail.'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                workspaces.create_workspace(bad, self._parent_dir.name, validator=validate_workspace_root)

        # Validator refusal removes the newly created empty directory cleanly.
        with self.assertRaisesRegex(ValueError, '凭据'):
            workspaces.create_workspace(
                '.ssh',
                self._parent_dir.name,
                validator=validate_workspace_root,
            )
        self.assertFalse((Path(self._parent_dir.name) / '.ssh').exists())

    def test_workspace_info_payload_prefers_active_registered_workspace(self) -> None:
        from personai.desktop.task_window import workspace_info_payload
        from personai.tools.policy import validate_workspace_root
        from personai.workspace import workspaces

        entry = workspaces.create_workspace(
            'focus-project',
            self._parent_dir.name,
            activate=True,
            validator=validate_workspace_root,
        )
        info = workspace_info_payload()
        self.assertTrue(info['ok'])
        self.assertTrue(os.path.samefile(info['root'], entry['path']))
        self.assertEqual(info['name'], 'focus-project')
        self.assertEqual(len(info['workspaces']), 1)
        self.assertTrue(info['defaultParent'])

    def test_set_workspace_updates_idle_session_and_rejects_running_or_stale(self) -> None:
        from personai.agent import file_permissions, sessions

        dir_a = Path(self._parent_dir.name) / 'proj-a'
        dir_b = Path(self._parent_dir.name) / 'proj-b'
        dir_a.mkdir()
        dir_b.mkdir()

        session = sessions.create_session(
            title='test-switch',
            kind='chat',
            harness_spec={'filePolicy': {'root': str(dir_a), 'preset': 'workspace-write'}},
        )
        sid = session['id']
        initial = file_permissions.get(sid)
        self.assertTrue(os.path.samefile(initial['root'], str(dir_a)))
        self.assertEqual(initial['revision'], 1)

        # No-op switch keeps revision unchanged.
        same = file_permissions.set_workspace(sid, str(dir_a), revision=1)
        self.assertEqual(same['revision'], 1)

        # Valid idle switch updates root and bumps revision.
        updated = file_permissions.set_workspace(sid, str(dir_b), revision=1)
        self.assertTrue(os.path.samefile(updated['root'], str(dir_b)))
        self.assertEqual(updated['revision'], 2)

        # Stale revision is rejected.
        with self.assertRaisesRegex(ValueError, '权限已变化'):
            file_permissions.set_workspace(sid, str(dir_a), revision=1)

        # Unsafe path (user home) is rejected.
        with self.assertRaises(ValueError):
            file_permissions.set_workspace(sid, str(Path.home()), revision=2)

        # Active running turn blocks workspace switching until completion.
        turn = sessions.start_turn(sid)
        self.assertIsNotNone(turn)
        with self.assertRaisesRegex(ValueError, '正在执行中'):
            file_permissions.set_workspace(sid, str(dir_a), revision=2)
        sessions.finish_turn(turn['id'], 'completed')

        # After turn finishes, switching succeeds again.
        restored = file_permissions.set_workspace(sid, str(dir_a), revision=2)
        self.assertTrue(os.path.samefile(restored['root'], str(dir_a)))
        self.assertEqual(restored['revision'], 3)


if __name__ == '__main__':
    unittest.main()
