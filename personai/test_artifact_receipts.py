"""Receipts from tools that write study/knowledge notes: read back, bounded, workspace-only.

The three tools never fabricate receipts from model text. A note outside the
current tool workspace cannot be checked later, so it is not registered and the
tool still succeeds. Everything runs on temporary directories and fake models.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.agent import artifacts
from personai import study_ingest
from personai.tools import learn_skill, schedule
from personai.tools.policy import LearnSkillConfig, ScheduleConfig, ToolsConfig


class ReceiptHelperTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.cfg = ToolsConfig(workspace_root=self.root)

    def test_receipt_reads_back_written_file(self):
        target = self.root / 'study' / '数学' / 'a.md'
        target.parent.mkdir(parents=True)
        target.write_bytes('# a\n正文\n'.encode('utf-8'))
        receipt = artifacts.receipt_for_written_file(target, config=self.cfg)
        self.assertEqual(receipt['path'], 'study/数学/a.md')
        self.assertEqual(receipt['workspaceRoot'], str(self.root))
        self.assertEqual(receipt['sha256'], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(receipt['sizeBytes'], target.stat().st_size)
        self.assertEqual(receipt['mtimeNs'], target.stat().st_mtime_ns)
        self.assertEqual(artifacts.normalize_outputs([receipt]), [receipt])

    def test_outside_workspace_missing_directory_or_oversize_yield_no_receipt(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        outside = Path(other.name) / 'x.md'
        outside.write_text('x', 'utf-8')
        self.assertIsNone(artifacts.receipt_for_written_file(outside, config=self.cfg))
        self.assertIsNone(artifacts.receipt_for_written_file(self.root / 'missing.md', config=self.cfg))
        self.assertIsNone(artifacts.receipt_for_written_file(self.root, config=self.cfg))
        big = self.root / 'big.bin'
        big.write_bytes(b'x' * 9)
        with patch.object(artifacts, 'MAX_CHECK_BYTES', 8):
            self.assertIsNone(artifacts.receipt_for_written_file(big, config=self.cfg))

    def test_batch_keeps_write_order_dedupes_and_caps(self):
        paths = []
        for i in range(25):
            path = self.root / f'n{i:02d}.md'
            path.write_text(str(i), 'utf-8')
            paths.append(path)
        receipts = artifacts.receipts_for_written_files(paths, config=self.cfg)
        self.assertEqual([r['path'] for r in receipts], [f'n{i:02d}.md' for i in range(artifacts.MAX_OUTPUTS)])
        receipts = artifacts.receipts_for_written_files([paths[0], paths[0], self.root / 'gone.md', paths[1]], config=self.cfg)
        self.assertEqual([r['path'] for r in receipts], ['n00.md', 'n01.md'])


class ToolReceiptTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.app_root = self.root / 'app'
        self.app_root.mkdir()
        self.cfg = ToolsConfig(workspace_root=self.app_root)
        self.enterContext(patch('personai.agent.artifacts.load_tools_config', return_value=self.cfg))
        self.enterContext(patch.object(study_ingest, 'get_app_root', return_value=self.app_root))

    def _source(self, count: int) -> Path:
        src = self.root / '资料'
        src.mkdir(exist_ok=True)
        for i in range(count):
            (src / f'{i:02d}.md').write_text(f'# {i}\n正文\n', 'utf-8')
        return src

    def test_import_study_material_registers_each_written_note(self):
        from personai.tools.builtin import tool_import_study_material

        result = tool_import_study_material({'path': str(self._source(2)), 'subject': '数学'})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(sorted(r['path'] for r in result.artifacts),
                         ['study/专升本/数学/00.md', 'study/专升本/数学/01.md'])
        for receipt in result.artifacts:
            self.assertEqual(receipt['workspaceRoot'], str(self.app_root))
            self.assertEqual(receipt['sha256'], hashlib.sha256((self.app_root / receipt['path']).read_bytes()).hexdigest())
        self.assertEqual(artifacts.normalize_outputs(result.artifacts), result.artifacts)
        self.assertNotIn('未登记', result.content)

    def test_import_caps_receipts_and_reports_the_rest(self):
        from personai.tools.builtin import tool_import_study_material

        result = tool_import_study_material({'path': str(self._source(22)), 'subject': '数学'})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.artifacts), artifacts.MAX_OUTPUTS)
        self.assertIn('2 篇笔记未登记收据', result.content)
        self.assertEqual(len(list((self.app_root / 'study' / '专升本' / '数学').glob('*.md'))), 22)

    def test_import_outside_tool_workspace_succeeds_without_receipts(self):
        from personai.tools.builtin import tool_import_study_material

        elsewhere = self.root / 'project'
        elsewhere.mkdir()
        with patch('personai.agent.artifacts.load_tools_config', return_value=ToolsConfig(workspace_root=elsewhere)):
            result = tool_import_study_material({'path': str(self._source(1)), 'subject': '数学'})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.artifacts, [])
        self.assertNotIn('未登记', result.content)

    def test_import_failure_has_no_receipts(self):
        from personai.tools.builtin import tool_import_study_material

        result = tool_import_study_material({'path': str(self.root / 'nope'), 'subject': '数学'})
        self.assertFalse(result.ok)
        self.assertEqual(result.artifacts, [])

    def _learn(self, review):
        learned = self.app_root / 'knowledge' / 'learned'
        with patch.object(learn_skill, 'load_learnskill_config', return_value=LearnSkillConfig(enabled=True)), \
                patch.object(learn_skill, '_review_content', return_value=review), \
                patch.object(learn_skill, '_learned_root', return_value=learned):
            return learn_skill.tool_learn_skill({'name': '写周报', 'content': '先列成果，再列风险。'}), learned

    def test_learn_skill_receipt_matches_installed_note(self):
        result, learned = self._learn((True, ''))
        self.assertTrue(result.ok, result.error)
        [receipt] = result.artifacts
        self.assertEqual(receipt['path'], 'knowledge/learned/写周报.md')
        self.assertEqual(receipt['sha256'], hashlib.sha256((learned / '写周报.md').read_bytes()).hexdigest())
        self.assertEqual(artifacts.normalize_outputs([receipt]), [receipt])

    def test_learn_skill_rejection_writes_nothing_and_has_no_receipt(self):
        result, learned = self._learn((False, '包含提示词注入'))
        self.assertFalse(result.ok)
        self.assertEqual(result.artifacts, [])
        self.assertFalse(learned.exists())

    def _study(self, saved):
        from personai import github_study

        with patch.object(schedule, 'load_schedule_config', return_value=ScheduleConfig(enabled=True)), \
                patch.object(github_study, 'study_repo', return_value=('## 对 personAi 的启发\n- 一点', '')), \
                patch.object(github_study, 'save_note', return_value=saved), \
                patch.object(github_study, 'load_studied', return_value=[]), \
                patch.object(github_study, 'save_studied'):
            return schedule.tool_study_trending_project({'repo': 'a/one'})

    def test_study_trending_project_receipt_for_saved_note(self):
        note = self.app_root / 'knowledge' / 'learned' / '精读 a-one.md'
        note.parent.mkdir(parents=True)
        note.write_text('> GitHub 热门项目精读\n## 对 personAi 的启发\n- 一点\n', 'utf-8')
        result = self._study(note)
        self.assertTrue(result.ok, result.error)
        self.assertEqual([r['path'] for r in result.artifacts], ['knowledge/learned/精读 a-one.md'])
        self.assertEqual(result.artifacts[0]['sha256'], hashlib.sha256(note.read_bytes()).hexdigest())

    def test_study_trending_project_unsaved_note_has_no_receipt(self):
        result = self._study(None)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.artifacts, [])
        self.assertNotIn('笔记已存进知识库', result.content)


class ImportReceiptEvidenceTest(unittest.TestCase):
    """The receipt travels tools.loop → tool_evidence → agent_artifacts like save_document's."""

    def test_receipts_reach_agent_artifacts_and_verify(self):
        from personai.agent import sessions as agent_sessions, tool_evidence
        from personai.agent.harness import HarnessSpec
        from personai.tools.builtin import tool_import_study_material
        from personai.tools.loop import run_tool_loop
        from personai.tools.registry import ToolRegistry
        from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            app_root = root / 'app'
            app_root.mkdir()
            src = root / '资料'
            src.mkdir()
            (src / 'a.md').write_text('# a\n正文\n', 'utf-8')
            cfg = ToolsConfig(workspace_root=app_root)
            with patch.dict(os.environ, {'PERSONAI_DATA_DIR': str(root / 'data')}), \
                    patch('personai.agent.artifacts.load_tools_config', return_value=cfg), \
                    patch.object(study_ingest, 'get_app_root', return_value=app_root):
                session = agent_sessions.create_session(
                    kind='task', harness_spec=HarnessSpec(objective='导入教材').to_dict())['id']
                turn = agent_sessions.start_turn(session)['id']
                registry = ToolRegistry()
                registry.register(ToolSpec(
                    name='import_study_material', description='导入',
                    parameters={'type': 'object', 'properties': {}},
                    handler=tool_import_study_material, requires_confirmation=True, risk='medium'))
                calls = []

                def complete(messages, **kwargs):
                    calls.append(messages)
                    if len(calls) == 1:
                        return ChatCompletionResult(tool_calls=[ToolCall(
                            'c1', 'import_study_material', {'path': str(src), 'subject': '数学'})])
                    return ChatCompletionResult(content='导入完成')

                run_tool_loop([], registry=registry, complete_fn=complete,
                              request_approval=lambda _: {'decision': 'approve'},
                              on_tool_evidence=lambda event: tool_evidence.record(session, turn, event))
                page = artifacts.page(session)
                self.assertEqual(page['total'], 1)
                item = page['items'][0]
                self.assertEqual(item['path'], 'study/专升本/数学/a.md')
                self.assertEqual(artifacts.verify(session, item['id'], config=cfg)['artifact']['verification']['status'], 'matches')
                (app_root / item['path']).write_text('改过了', 'utf-8')
                self.assertEqual(artifacts.verify(session, item['id'], config=cfg)['artifact']['verification']['status'], 'changed')


if __name__ == '__main__':
    unittest.main()
