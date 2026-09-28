from __future__ import annotations

import dataclasses
import hashlib
import json
import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QObject, Signal
from personai.agent import (
    sessions as agent_sessions,
    evaluation as agent_evaluation,
    auto_evaluation as agent_auto_evaluation,
    session_service as agent_session_service,
    artifacts,
    tool_evidence,
)
from personai.agent.harness import HarnessRuntime, HarnessSpec
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.desktop.task_window import _TaskCanvasBridge
from personai.tools.documents import save_document, register_document_tool
from personai.tools.loop import run_tool_loop, ToolEvidenceError
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolResult, ToolSpec


class ArtifactsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': str(self.root / 'data')}))
        self.cfg = ToolsConfig(workspace_root=self.root, allowed_paths=['deliverables/'])
        self.enterContext(patch('personai.tools.documents.load_tools_config', return_value=self.cfg))
        self.enterContext(patch('personai.agent.artifacts.load_tools_config', return_value=self.cfg))
        self.session = agent_sessions.create_session(kind='task', harness_spec=HarnessSpec(objective='Write docs',
            task_contract={'acceptanceCriteria': ['Installation steps']}).to_dict())['id']
        self.turn = agent_sessions.start_turn(self.session)['id']

    def execute(self, *, decision='approve', filename='guide.md', fail_persist=False):
        registry = ToolRegistry()
        register_document_tool(registry)
        calls = []
        def complete(messages, **kwargs):
            calls.append(messages)
            return (ChatCompletionResult(tool_calls=[ToolCall('call', 'save_document',
                {'filename': filename, 'content': '# Installation\nRun setup.'})]) if len(calls) == 1
                else ChatCompletionResult(content='Saved guide.md'))
        def evidence(event):
            if fail_persist and event['status'] == 'completed':
                with patch('personai.agent.artifacts.record_outputs', side_effect=OSError('disk full')):
                    tool_evidence.record(self.session, self.turn, event)
            else:
                tool_evidence.record(self.session, self.turn, event)
        run_tool_loop([], registry=registry, complete_fn=complete,
            request_approval=lambda _: {'decision': decision}, on_tool_evidence=evidence)
        return artifacts.page(self.session)['items']

    def finish(self):
        agent_sessions.append_message(self.session, role='assistant', content='Saved guide.md', kind='response')
        agent_sessions.finish_turn(self.turn, 'completed')
        agent_sessions.finish_session(self.session, 'completed')

    def test_real_write_receipt_and_evidence_survive_reopen(self):
        item, = self.execute()
        self.assertEqual((self.root / item['path']).read_text('utf-8'), '# Installation\nRun setup.')
        self.assertEqual(item['sha256'], hashlib.sha256(b'# Installation\nRun setup.').hexdigest())
        self.assertEqual(item['verification'], {})
        self.assertEqual(HarnessRuntime().artifact_evidence(self.session, item['id'])['status'], 'completed')
        with patch('personai.agent.artifacts.safe_local_path', side_effect=AssertionError('listing must not stat')):
            self.assertEqual(HarnessRuntime().artifacts(self.session)['items'], [item])
        with agent_sessions.read_snapshot():
            with patch.object(agent_sessions.sqlite3, 'connect', side_effect=AssertionError('nested connection')):
                self.assertEqual(artifacts.page(self.session)['total'], 1)

    def test_reject_no_file_and_no_fabricated_path_from_text(self):
        self.assertEqual(self.execute(decision='reject'), [])
        self.assertFalse((self.root / 'deliverables').exists())
        tool_evidence.record(self.session, self.turn, {'executionId': 'claim', 'name': 'read',
            'status': 'completed', 'executed': True, 'resultSummary': 'Saved C:/guide.md'})
        self.assertEqual(artifacts.page(self.session)['items'], [])

    def test_no_overwrite_traversal_disabled_or_unauthorized_directory(self):
        self.execute()
        for filename in ('guide.md', '../other.md', 'C:/bad.md', 'CON.txt', 'script.py', 'file.txt:stream'):
            result = save_document({'filename': filename, 'content': 'new'})
            self.assertFalse(result.ok, filename)
        self.assertEqual((self.root / 'deliverables/guide.md').read_text('utf-8'), '# Installation\nRun setup.')
        self.assertFalse(save_document({'filename': 'other.md', 'content': 'x'},
            config=dataclasses.replace(self.cfg, enabled=False)).ok)
        self.assertFalse(save_document({'filename': 'other.md', 'content': 'x'},
            config=dataclasses.replace(self.cfg, allowed_paths=['study/'])).ok)

    def test_verify_match_change_missing_and_size_limit(self):
        item, = self.execute()
        self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'matches')
        file = self.root / item['path']
        file.write_text('changed', encoding='utf-8')
        self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'changed')
        file.write_bytes(b'x' * 100001)
        self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'too_large')
        file.unlink()
        self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'missing')

    def test_verify_respects_current_workspace_and_policy(self):
        item, = self.execute()
        for cfg in (dataclasses.replace(self.cfg, workspace_root=self.root / 'new'),
                    dataclasses.replace(self.cfg, enabled=False),
                    dataclasses.replace(self.cfg, denied_paths=['deliverables/'])):
            result = artifacts.verify(self.session, item['id'], config=cfg)
            self.assertEqual(result['artifact']['verification']['status'], 'restricted')
        with patch('pathlib.Path.lstat', return_value=type('Stat', (), {'st_mode': 0, 'st_file_attributes': 0x400})()):
            self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'restricted')

    def test_atomic_receipt_failure_does_not_claim_completion_or_replay_write(self):
        with self.assertRaises(ToolEvidenceError):
            self.execute(fail_persist=True)
        self.assertTrue((self.root / 'deliverables/guide.md').exists())
        self.assertEqual(artifacts.page(self.session)['total'], 0)
        self.assertEqual(tool_evidence.page(self.session)['items'][0]['status'], 'running')
        tool_evidence.settle(self.session)
        self.assertEqual(tool_evidence.page(self.session)['items'][0]['status'], 'interrupted')

    def test_terminal_cancelled_cannot_add_late_artifact(self):
        receipt = save_document({'filename': 'guide.md', 'content': 'x'}).artifacts
        tool_evidence.record(self.session, self.turn, {'executionId': 'cancel', 'status': 'interrupted'})
        tool_evidence.record(self.session, self.turn, {'executionId': 'cancel', 'status': 'completed', 'executed': True, 'artifacts': receipt})
        for status in ('failed', 'rejected', 'skipped'):
            tool_evidence.record(self.session, self.turn, {'executionId': status, 'status': status, 'executed': True, 'artifacts': receipt})
        self.assertEqual(artifacts.page(self.session)['total'], 0)

    def test_receipts_ignore_unsafe_locators_and_redacted_credentials(self):
        receipt = save_document({'filename': 'guide.md', 'content': 'x'}).artifacts[0]
        for path in ('../secret.md', '/tmp/file.md', 'https://example.test/file', 'a\\file.md', './/file.md'):
            self.assertEqual(artifacts.normalize_outputs([{**receipt, 'path': path}]), [])
        self.assertEqual(artifacts.normalize_outputs([receipt], secrets=('guide',)), [])

    def test_acceptance_owns_links_and_preserves_snapshot_for_rework(self):
        item, = self.execute()
        artifacts.verify(self.session, item['id'])
        self.finish()
        agent_evaluation.begin(self.session)
        result = agent_evaluation.update(self.session, status='rejected', results=[
            {'id': 'contract-1', 'label': 'Installation steps', 'passed': False, 'note': 'More detail',
             'artifactIds': [item['id']], 'evidence': [{'path': 'forged'}]}])
        self.assertTrue(result['ok'])
        saved = result['evaluation']['results'][0]['evidence'][0]
        self.assertEqual(saved['path'], item['path'])
        (self.root / item['path']).write_text('later', encoding='utf-8')
        artifacts.verify(self.session, item['id'])
        self.assertEqual(agent_evaluation.get(self.session)['results'][0]['evidence'][0]['verification']['status'], 'matches')
        request = agent_session_service.build_rework_request(self.session)
        self.assertIn(item['path'], request['desc'])
        self.assertIn(item['execution_id'], request['desc'])
        self.assertIn(item['sha256'], request['desc'])
        self.assertEqual(request['taskContract']['acceptanceCriteria'], ['Installation steps'])
        other = agent_sessions.create_session(kind='task')['id']
        agent_sessions.finish_session(other, 'completed')
        agent_evaluation.begin(other, criteria=['Other'])
        denied = agent_evaluation.update(other, status='accepted', results=[{'id': 'criterion-1', 'artifactIds': [item['id']]}])
        self.assertFalse(denied['ok'])
        self.assertIsNone(HarnessRuntime().artifact_evidence(other, item['id']))

    def test_pagination_isolation_and_record_deletion_keeps_files(self):
        for i in range(4):
            self.execute(filename=f'{i}.md')
        latest = artifacts.page(self.session, limit=2)
        oldest = artifacts.page(self.session, before=latest['nextBefore'], limit=2)
        self.assertTrue(latest['hasMore'])
        self.assertFalse(oldest['hasMore'])
        self.assertEqual(len({x['id'] for x in latest['items'] + oldest['items']}), 4)
        self.finish()
        self.assertTrue(agent_sessions.delete_session(self.session))
        self.assertEqual(artifacts.page(self.session)['items'], [])
        self.assertTrue((self.root / 'deliverables/0.md').exists())

    def test_auto_review_sees_metadata_without_reading_files_or_extra_model_calls(self):
        item, = self.execute()
        self.finish()
        messages = []
        def complete(value):
            messages.append(value)
            return json.dumps({'verdict': 'blocked', 'summary': 'Cannot judge file contents',
                'results': [{'id': 'contract-1', 'passed': False, 'note': 'Need content review'}]})
        with patch('personai.agent.artifacts._check', side_effect=AssertionError('no implicit reads')):
            result = agent_auto_evaluation.review_session(self.session, complete=complete)
        self.assertTrue(result['ok'])
        self.assertEqual(len(messages), 1)
        rendered = json.dumps(messages, ensure_ascii=False)
        self.assertIn(item['sha256'], rendered)
        self.assertIn('不包含文件正文', rendered)
        self.assertNotIn('# Installation', rendered)

    def test_read_text_is_bounded_and_refuses_changed_or_binary_files(self):
        item, = self.execute()
        result = artifacts.read_text(self.session, item['id'])
        self.assertTrue(result['ok'])
        self.assertEqual(result['text'], '# Installation\nRun setup.')
        self.assertFalse(result['truncated'])
        self.assertEqual(result['artifact']['verification']['status'], 'matches')
        self.assertEqual(artifacts.get(self.session, item['id'])['verification']['status'], 'matches')
        limited = artifacts.read_text(self.session, item['id'], limit=5)
        self.assertEqual((limited['text'], limited['truncated'], limited['totalChars']), ('# Ins', True, 25))
        self.assertEqual(artifacts.read_text(self.session, item['id'], limit=10 ** 9)['text'], '# Installation\nRun setup.')
        (self.root / item['path']).write_text('edited after delivery', encoding='utf-8')
        refused = artifacts.read_text(self.session, item['id'])
        self.assertEqual((refused['ok'], refused['reason']), (False, 'changed'))
        self.assertNotIn('text', refused)
        self.assertEqual(artifacts.get(self.session, item['id'])['verification']['status'], 'changed')
        (self.root / item['path']).unlink()
        self.assertEqual(artifacts.read_text(self.session, item['id'])['reason'], 'missing')
        self.assertEqual(artifacts.read_text(self.session, 'nope')['reason'], 'artifact_not_found')
        with agent_sessions._connect() as conn:
            conn.execute("UPDATE agent_artifacts SET path='deliverables/report.pdf' WHERE id=?", (item['id'],))
        self.assertEqual(artifacts.read_text(self.session, item['id'])['reason'], 'not_text')
        self.assertEqual(HarnessRuntime().artifact_content(self.session, item['id'])['reason'], 'not_text')

    def test_auto_review_reads_excerpts_only_when_enabled_and_only_matching_text(self):
        item, = self.execute()
        changed, = [x for x in self.execute(filename='changed.md') if x['path'].endswith('changed.md')]
        (self.root / changed['path']).write_text('tampered', encoding='utf-8')
        self.finish()
        messages = []
        def complete(value):
            messages.append(value)
            return json.dumps({'verdict': 'rejected', 'summary': 'Guide is incomplete',
                'results': [{'id': 'contract-1', 'passed': False, 'note': 'No launch steps'}]})
        with patch('personai.agent.auto_evaluation.load_app_config',
                   return_value={'autoReview': {'enabled': True, 'readArtifacts': True}}):
            result = agent_auto_evaluation.review_session(self.session, complete=complete)
        self.assertTrue(result['ok'])
        self.assertEqual(len(messages), 1)
        prompt = messages[0][-1]['content']
        self.assertIn('【交付文件正文节选】', prompt)
        self.assertIn('# Installation\nRun setup.', prompt)
        self.assertNotIn('tampered', prompt)
        self.assertIn('changed.md：当前文件与交付收据不一致，未读取正文', prompt)
        self.assertEqual(artifacts.get(self.session, changed['id'])['verification']['status'], 'changed')
        self.assertEqual(artifacts.get(self.session, item['id'])['verification']['status'], 'matches')
        # Default configuration keeps the original metadata-only contract.
        with patch('personai.agent.artifacts._check', side_effect=AssertionError('no implicit reads')):
            agent_auto_evaluation.review_session(self.session, complete=complete, force=True)
        self.assertNotIn('【交付文件正文节选】', messages[1][-1]['content'])

    def test_excerpt_budget_caps_files_and_total_characters(self):
        for i in range(7):
            self.execute(filename=f'part{i}.md')
        items = artifacts.page(self.session)['items']
        with patch.object(agent_auto_evaluation, '_EXCERPT_TOTAL', 60), \
                patch.object(agent_auto_evaluation, '_EXCERPT_CHARS', 26):
            rendered = agent_auto_evaluation.artifact_excerpts(self.session, items)
        self.assertNotIn('part0.md', rendered)
        self.assertNotIn('part1.md', rendered)
        # 25-char files against a 60-char budget: two whole, one cut to 10 chars, two not read.
        self.assertEqual(rendered.count('# Installation\nRun setup.'), 2)
        self.assertEqual(rendered.count('（全文；'), 2)
        self.assertEqual(rendered.count('（节选，已截断；'), 1)
        self.assertEqual(rendered.count('正文预算已用完，未读取'), 2)
        self.assertLess(rendered.index('part6.md'), rendered.index('part5.md'))

    def test_link_snapshot_uses_one_db_read_and_rejects_unknown_criterion(self):
        item, = self.execute()
        with agent_sessions.read_snapshot():
            with patch.object(agent_sessions.sqlite3, 'connect', side_effect=AssertionError('nested connection')):
                links = artifacts.link_results(self.session, [{'id': 'c', 'artifactIds': [item['id']]}], [{'id': 'c'}])
                self.assertEqual(links[0]['evidence'][0]['id'], item['id'])
        with self.assertRaisesRegex(ValueError, 'criterion_not_found'):
            artifacts.link_results(self.session, [{'id': 'foreign', 'artifactIds': [item['id']]}], [{'id': 'c'}])
        with self.assertRaisesRegex(ValueError, 'invalid_artifact_links'):
            artifacts.link_results(self.session, [{'id': 'c', 'artifactIds': [item['id']] * 21}], [{'id': 'c'}])

    def test_new_schema_opens_old_database_without_backfill(self):
        self.execute()
        with agent_sessions._connect() as conn:
            conn.execute('DROP TABLE agent_artifacts')
        self.assertEqual(artifacts.page(self.session)['total'], 0)
        self.assertEqual(tool_evidence.page(self.session)['total'], 1)

    def test_verify_file_changed_during_check_is_not_reported_as_match(self):
        item, = self.execute()
        calls, actual = [], artifacts.safe_local_path
        def check(*args):
            path = actual(*args)
            calls.append(True)
            if len(calls) == 2:
                path.write_text('changed concurrently', encoding='utf-8')
            return path
        with patch('personai.agent.artifacts.safe_local_path', side_effect=check):
            self.assertEqual(artifacts.verify(self.session, item['id'])['artifact']['verification']['status'], 'unstable')

    def test_live_artifact_event_does_not_refresh_entire_workspace(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        window = QObject()
        bridge = _TaskCanvasBridge(None, window)
        self.addCleanup(bridge._cleanup)
        with patch.object(bridge, '_publish_snapshot') as refresh:
            bridge._publish_session_event(json.dumps({'type': 'agent.artifact.updated', 'payload': {'sessionId': self.session}}))
            refresh.assert_not_called()
        app.processEvents()

    def test_real_host_runtime_propagates_structured_receipt(self):
        registry = ToolRegistry()
        register_document_tool(registry)
        seen = []
        def complete(messages, **kwargs):
            seen.append(messages)
            if len(seen) == 1:
                return ChatCompletionResult(tool_calls=[ToolCall('write', 'save_document', {'filename': 'host.md', 'content': 'Guide'})])
            return ChatCompletionResult(content='Done')
        host, finished = AgentHost(), threading.Event()
        host.register_runtime_adapter(ChatApiRuntimeAdapter(complete_fn=complete, tools_enabled=True,
            stream_fn=lambda *a, **k: 'Done', resolve_default=lambda _: object()), replace=True)
        self.addCleanup(host.clear_runtime_bindings)
        self.enterContext(patch('personai.tools.registry.get_default_registry', return_value=registry))
        self.enterContext(patch('personai.assistant_identity.build_task_prompt', return_value='Test pet'))
        waiting, interactions = threading.Event(), []
        def interaction(payload):
            if payload.get('type') == 'confirmation' and payload.get('status') == 'waiting':
                interactions.append(payload)
                waiting.set()
        run = host.start_agent('agent-target-personai-pet', kind='task', content='Save docs',
            events=RuntimeEvents(on_interaction=interaction, on_finished=lambda _: finished.set()))
        try:
            self.assertTrue(waiting.wait(3))
            self.assertFalse((self.root / 'deliverables/host.md').exists())
            response = host.respond_to_interaction(run['sessionId'], interactions[0]['interactionId'],
                'approve', client_submit_id='approve-test-doc')
            self.assertTrue(response['ok'])
            self.assertTrue(finished.wait(3))
        finally:
            host.cancel_session(run['sessionId'])
            finished.wait(3)
        self.assertEqual(artifacts.page(run['sessionId'])['total'], 1)


class ArtifactBridgeTest(unittest.TestCase):
    def test_file_check_does_not_block_gui_and_is_bounded(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        class Window(QObject):
            finished = Signal(int)
        window = Window()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'PERSONAI_DATA_DIR': directory}):
            bridge = _TaskCanvasBridge(None, window)
            release, started = threading.Event(), threading.Event()
            def verify(*args):
                started.set()
                release.wait(3)
                return {'ok': False, 'reason': 'artifact_not_found'}
            try:
                with patch.object(bridge._harness, 'verify_artifact', side_effect=verify):
                    self.assertTrue(json.loads(bridge.verifyArtifact('s', 'a', 'request'))['ok'])
                    self.assertTrue(started.wait(1))
                    self.assertFalse(json.loads(bridge.verifyArtifact('s', 'a', 'second'))['ok'])
                    # Text reads share the same single worker: refused while a check is running.
                    self.assertEqual(json.loads(bridge.artifactContent('s', 'a', 'third'))['reason'], 'check_busy')
                    app.processEvents()
                    release.set()
            finally:
                release.set()
                bridge._cleanup()

    def test_content_read_runs_in_background_and_answers_with_request_id(self):
        import time
        app = QCoreApplication.instance() or QCoreApplication([])
        window = QObject()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'PERSONAI_DATA_DIR': directory}):
            bridge = _TaskCanvasBridge(None, window)
            answers = []
            bridge.artifactChecked.connect(lambda payload: answers.append(json.loads(payload)))
            try:
                with patch.object(bridge._harness, 'artifact_content',
                                  return_value={'ok': True, 'text': 'Guide', 'truncated': False}):
                    self.assertTrue(json.loads(bridge.artifactContent('s', 'a', 'read-1'))['ok'])
                    # The worker emits from its own thread; the answer is queued to the GUI thread.
                    deadline = time.monotonic() + 3
                    while not answers and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.02)
                self.assertEqual(answers[0]['requestId'], 'read-1')
                self.assertEqual(answers[0]['sessionId'], 's')
                self.assertEqual(answers[0]['text'], 'Guide')
                self.assertFalse(json.loads(bridge.artifactContent('s', 'a', ''))['ok'])
            finally:
                bridge._cleanup()
