"""Stage 2 automation tests: auto-commit memory, default preset persistence, and /compact."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class Stage2AutomationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._data_dir = tempfile.TemporaryDirectory()
        self._work_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._data_dir.cleanup)
        self.addCleanup(self._work_dir.cleanup)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': self._data_dir.name}))

    def test_high_confidence_memory_auto_commits_when_enabled(self) -> None:
        from personai.admin import config as admin_config
        from personai.memory import facts

        fake_llm_output = json.dumps({
            'memories': [
                {'type': 'user_preference', 'key': 'editor', 'value': 'Neovim', 'confidence': 0.92},
                {'type': 'user_preference', 'key': 'tea', 'value': '乌龙茶', 'confidence': 0.76},
            ]
        }, ensure_ascii=False)

        # Default (autoCommitMemory=False): both go to pendingMemories.
        written = facts.extract_from_conversation(
            '我平时写代码主要用 Neovim，偶尔也喝点乌龙茶。',
            '记住了。',
            pending=True,
            complete=lambda *a, **kw: fake_llm_output,
        )
        self.assertEqual(written, 2)
        mem = facts.load_memory()
        self.assertEqual(len(mem['pendingMemories']), 2)
        self.assertNotIn('editor', mem['userPreferences'])

        # Turn on autoCommitMemory (threshold 0.85) via admin config.
        snap = admin_config.snapshot('memory')
        values = {**snap['values'], 'autoCommitMemory': True, 'autoCommitMinConfidence': 0.85}
        admin_config.save('memory', snap['revision'], values)
        self.assertEqual(facts.auto_commit_threshold(), 0.85)

        # Clear pending queue and run again: high confidence auto-commits, low stays pending.
        mem['pendingMemories'] = []
        facts.save_memory(mem)
        written2 = facts.extract_from_conversation(
            '我平时写代码主要用 Neovim，偶尔也喝点乌龙茶。',
            '记住了。',
            pending=True,
            complete=lambda *a, **kw: fake_llm_output,
        )
        self.assertEqual(written2, 2)
        mem2 = facts.load_memory()
        self.assertEqual(mem2['userPreferences']['editor']['value'], 'Neovim')
        self.assertEqual(len(mem2['pendingMemories']), 1)
        self.assertEqual(mem2['pendingMemories'][0]['key'], 'tea')

    def test_default_permission_preset_persists_and_enforces_full_access_guard(self) -> None:
        from personai.admin import config as admin_config
        from personai.agent import file_permissions
        from personai.desktop.task_window import workspace_info_payload

        self.assertEqual(file_permissions.default_ui_preset(), 'workspace-write')
        self.assertEqual(workspace_info_payload()['defaultPreset'], 'workspace-write')

        # Switching to read-only persists cleanly.
        snap = admin_config.snapshot('execution')
        admin_config.save('execution', snap['revision'], {
            **snap['values'], 'tools.defaultPermissionPreset': 'read-only',
        })
        self.assertEqual(file_permissions.default_ui_preset(), 'read-only')
        self.assertEqual(workspace_info_payload()['defaultPreset'], 'read-only')

        # danger-full-access is refused while allowFullAccess is False.
        snap2 = admin_config.snapshot('execution')
        with self.assertRaisesRegex(ValueError, '允许会话选择完全文件访问'):
            admin_config.save('execution', snap2['revision'], {
                **snap2['values'],
                'tools.allowFullAccess': False,
                'tools.defaultPermissionPreset': 'danger-full-access',
            })

        # Enabling allowFullAccess allows persisting danger-full-access.
        admin_config.save('execution', snap2['revision'], {
            **snap2['values'],
            'tools.allowFullAccess': True,
            'tools.defaultPermissionPreset': 'danger-full-access',
        })
        self.assertEqual(file_permissions.default_ui_preset(), 'danger-full-access')

    def test_manual_compact_summarizes_older_turns_and_blocks_running_session(self) -> None:
        from personai.agent import compaction, compaction_store, sessions
        from personai.workspace.slash_commands import slash_commands

        # /compact is reserved and cannot be overridden by user templates.
        self.assertEqual(slash_commands(Path(self._data_dir.name), 'compact')['kind'], 'unknown')

        proj = Path(self._work_dir.name) / 'demo-chat'
        proj.mkdir()
        session = sessions.create_session(
            title='long-chat',
            kind='chat',
            harness_spec={'filePolicy': {'root': str(proj), 'preset': 'workspace-write'}},
        )
        sid = session['id']

        def add_turn(idx: int, user_text: str, assistant_text: str) -> None:
            turn = sessions.start_turn(sid)
            sessions.append_message(sid, role='user', kind='text', content=user_text, turn_id=turn['id'])
            sessions.append_message(sid, role='assistant', kind='text', content=assistant_text, turn_id=turn['id'])
            sessions.finish_turn(turn['id'], 'completed')

        # Fewer than 3 turns -> skips cleanly without calling model.
        add_turn(1, '第一轮问题：设计插件方案', '第一轮答复：先规划接口与隔离。')
        add_turn(2, '第二轮问题：配置加密怎么做', '第二轮答复：复用凭据加密存储。')
        fake_cfg = SimpleNamespace(base_url='http://127.0.0.1:9999', api_key='sk-secret-xyz', model='demo', protocol='openai', context_window=32000)
        too_short = compaction.compact_session_manually(
            sid, config=fake_cfg, complete=lambda *a, **kw: (_ for _ in ()).throw(AssertionError('should not call')),
        )
        self.assertTrue(too_short['ok'])
        self.assertFalse(too_short['compacted'])

        # Add 2 more turns (total 4): turns 1-2 should be compacted, 3-4 preserved.
        add_turn(3, '第三轮问题：前端怎么布局', '第三轮答复：扁平侧栏加页内标签。')
        add_turn(4, '第四轮问题：确认验证命令', '第四轮答复：运行 vitest 和 unittest。')

        captured_prompts: list = []

        def fake_complete(messages, **kwargs):
            captured_prompts.append(messages)
            return SimpleNamespace(
                content='摘要：已完成插件接口设计与凭据加密规划（保留重点：接口约束）。密钥 sk-secret-xyz 不应泄露。',
                tool_calls=None,
                finish_reason='stop',
            )

        res = compaction.compact_session_manually(
            sid, focus='接口约束', keep_turns=2, config=fake_cfg, complete=fake_complete,
        )
        self.assertTrue(res['ok'])
        self.assertTrue(res['compacted'])
        self.assertEqual(res['compactedMessages'], 4)
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn('接口约束', captured_prompts[0][1]['content'])

        # Verify durable checkpoint exists and secret was redacted.
        ckpt, remaining = compaction_store.snapshot_idle(sid, limit=100)
        self.assertGreater(ckpt.through_version, 0)
        self.assertIn('已完成插件接口设计', ckpt.summary)
        self.assertNotIn('sk-secret-xyz', ckpt.summary)
        self.assertEqual(len(remaining), 4)  # turns 3 and 4 retained

        # Running again immediately has only 2 remaining turns -> no-op.
        again = compaction.compact_session_manually(sid, keep_turns=2, config=fake_cfg, complete=fake_complete)
        self.assertTrue(again['ok'])
        self.assertFalse(again['compacted'])

        # Active running turn blocks /compact cleanly.
        live_turn = sessions.start_turn(sid)
        with self.assertRaisesRegex(ValueError, '正在回复中'):
            compaction.compact_session_manually(sid, config=fake_cfg, complete=fake_complete)
        sessions.finish_turn(live_turn['id'], 'completed')


if __name__ == '__main__':
    unittest.main()
