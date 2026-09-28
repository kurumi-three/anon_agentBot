from __future__ import annotations

import json
import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject, Signal
from personai.agent import (
    sessions as agent_sessions,
    evaluation as agent_evaluation,
    auto_evaluation as agent_auto_evaluation,
)
from personai import task_service
from personai.agent.harness import HarnessRuntime, HarnessSpec
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.agent.contract import normalize_contract
from personai.desktop.task_window import _TaskCanvasBridge
from personai.desktop.workspace_manager import WorkspaceManager
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec

CONTRACT = {'scope': 'Only docs/', 'constraints': 'Do not delete or edit source',
            'acceptanceCriteria': ['Installation steps', 'Startup instructions']}


class _Window(QObject):
    finished = Signal(int)


class TaskContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name}))
        self.enterContext(patch('personai.assistant_identity.build_task_prompt', return_value='Pet persona and memory'))
        self.host = AgentHost()
        self.enterContext(patch('personai.agent.host._default_host', self.host))
        self.addCleanup(self.host.clear_runtime_bindings)
        self.harness = HarnessRuntime()
        self.manager = WorkspaceManager()
        self.window = _Window()
        self.bridge = _TaskCanvasBridge(self.manager, self.window)
        self.addCleanup(self.bridge._cleanup)
        self.addCleanup(self.manager.shutdown)

    def completed_session(self, contract=CONTRACT):
        spec = HarnessSpec(objective='Organize docs', task_contract=contract)
        session = agent_sessions.create_session(kind='task', harness_spec=spec.to_dict())
        agent_sessions.append_message(session['id'], role='assistant', kind='response', content='Deliverable')
        agent_sessions.finish_session(session['id'], 'completed')
        return session['id']

    def test_optional_old_tasks_and_strict_validation_before_creation(self):
        self.assertEqual(normalize_contract(), {})
        self.assertNotIn('taskContract', task_service.create_task('Old style'))
        self.assertNotIn('taskContract', HarnessSpec(objective='Simple task').to_dict())
        count = len(task_service.list_tasks())
        for bad in ([], {'allowTools': True}, {'scope': 123}, {'scope': 'x' * 2001},
                    {'acceptanceCriteria': ['x'] * 21}, {'acceptanceCriteria': ['x' * 501]}):
            with self.subTest(bad=type(bad).__name__):
                response = json.loads(self.bridge.createConfirmedTask('Title', '', json.dumps(bad)))
                self.assertFalse(response['result']['ok'])
                self.assertEqual(len(task_service.list_tasks()), count)
        self.assertFalse(json.loads(self.bridge.createConfirmedTask('', '', '{}'))['result']['ok'])
        self.assertFalse(json.loads(self.bridge.createConfirmedTask('Title', '', '{broken'))['result']['ok'])

    def test_create_is_persistent_without_execution_or_permission_changes(self):
        with patch.object(self.manager, 'start_canvas_task') as start:
            response = json.loads(self.bridge.createConfirmedTask('Title', 'Description', json.dumps(CONTRACT)))
        self.assertTrue(response['result']['ok'])
        start.assert_not_called()
        task = task_service.get_task(response['result']['taskId'])
        self.assertEqual(task['taskContract'], CONTRACT)
        self.assertEqual(WorkspaceManager().task_overview()[0]['taskContract'], CONTRACT)
        self.assertEqual(agent_sessions.list_sessions(), [])
        task_service.update_task(task['id'], result='status change', taskContract={'scope': 'mutated'})
        self.assertEqual(task_service.get_task(task['id'])['taskContract'], CONTRACT)

    def test_runtime_and_followup_both_receive_contract_with_pet_identity(self):
        seen = []
        def stream(messages, **kwargs):
            seen.append(list(messages))
            return 'Finished'
        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(stream_fn=stream,
            resolve_default=lambda _: object(), tools_enabled=False), replace=True)
        done = threading.Event()
        result = self.harness.start(HarnessSpec(objective='Organize docs', task_contract=CONTRACT),
            runtime_events=RuntimeEvents(on_finished=lambda _: done.set()))
        self.assertTrue(done.wait(3))
        done.clear()
        self.host.send_input(result['sessionId'], 'Add examples',
            events=RuntimeEvents(on_finished=lambda _: done.set()))
        self.assertTrue(done.wait(3))
        self.assertEqual(len(seen), 2)
        for messages in seen:
            system = messages[0]['content']
            for text in ('Pet persona and memory', CONTRACT['scope'], CONTRACT['constraints'], 'Installation steps'):
                self.assertIn(text, system)
        with patch('personai.agent.host._default_host', AgentHost()):
            detail = HarnessRuntime().detail(result['sessionId'])
        self.assertEqual(detail['harnessSpec']['taskContract'], CONTRACT)

    def test_manager_launch_transfers_the_saved_contract(self):
        task = self.manager.create_canvas_task('Title', 'Description', task_contract=CONTRACT)
        captured = []
        def start(spec, **kwargs):
            captured.append(spec)
            return {'sessionId': 'fake-run'}
        with patch.object(HarnessRuntime, 'start', side_effect=start):
            self.assertTrue(self.manager.start_canvas_task(task['id']))
        self.assertEqual(captured[0].to_dict()['taskContract'], CONTRACT)
        self.assertEqual(captured[0].workspace_id, task['id'])

    def test_manual_acceptance_cannot_drop_or_downgrade_original_criteria(self):
        session_id = self.completed_session()
        result = self.harness.begin_evaluation(session_id, criteria=[
            {'id': 'collision', 'label': 'Installation steps', 'required': False},
            {'id': 'contract-1', 'label': 'Additional review', 'required': False}])
        criteria = result['evaluation']['criteria']
        self.assertEqual([c['label'] for c in criteria], [*CONTRACT['acceptanceCriteria'], 'Additional review'])
        self.assertEqual([c['required'] for c in criteria], [True, True, False])
        self.assertEqual(len(set(c['id'] for c in criteria)), 3)
        agent_sessions.append_message(session_id, role='assistant', kind='response', content='New output')
        newer = self.harness.begin_evaluation(session_id, criteria=[])['evaluation']
        self.assertNotEqual(newer['id'], result['evaluation']['id'])
        self.assertEqual([c['label'] for c in newer['criteria']], CONTRACT['acceptanceCriteria'])

    def test_auto_review_uses_original_scope_constraints_and_criteria(self):
        session_id = self.completed_session()
        requests = []
        def review(messages):
            requests.append(messages)
            return json.dumps({'verdict': 'accepted', 'summary': 'Checked', 'results': [
                {'id': 'contract-1', 'passed': True}, {'id': 'contract-2', 'passed': True}]})
        result = agent_auto_evaluation.review_session(session_id, complete=review)
        self.assertEqual(result['evaluation']['status'], 'accepted')
        self.assertEqual(len(requests), 1)
        for text in [CONTRACT['scope'], CONTRACT['constraints'], *CONTRACT['acceptanceCriteria']]:
            self.assertIn(text, requests[0][-1]['content'])

    def test_rework_persists_contract_and_does_not_start_or_modify_source(self):
        session_id = self.completed_session()
        original = agent_sessions.get_harness_spec(session_id)
        self.harness.begin_evaluation(session_id)
        self.harness.submit_evaluation(session_id, status='rejected', summary='Needs details')
        with patch.object(self.manager, 'start_canvas_task') as start:
            response = json.loads(self.bridge.createReworkTask(session_id, 'Add examples'))
        start.assert_not_called()
        task = task_service.get_task(response['result']['taskId'])
        self.assertEqual(task['taskContract'], CONTRACT)
        self.assertIn(CONTRACT['constraints'], task['desc'])
        self.assertIn('Needs details', task['desc'])
        self.assertEqual(agent_sessions.get_harness_spec(session_id), original)

    def test_confirmed_task_still_waits_for_tool_permission(self):
        registry, invoked = ToolRegistry(), Mock(return_value='written')
        registry.register(ToolSpec(name='write', description='Permission test', parameters={},
            handler=invoked, requires_confirmation=True))
        self.enterContext(patch('personai.tools.registry.get_default_registry', return_value=registry))
        waiting, done, interactions, calls = threading.Event(), threading.Event(), [], []
        def complete(messages, **kwargs):
            calls.append(True)
            return (ChatCompletionResult(tool_calls=[ToolCall('one', 'write')])
                    if len(calls) == 1 else ChatCompletionResult(content='Declined'))
        def interaction(event):
            if event.get('type') == 'confirmation' and event.get('status') == 'waiting':
                interactions.append(event)
                waiting.set()
        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(complete_fn=complete,
            stream_fn=lambda *_a, **_k: 'unused', resolve_default=lambda _: object(), tools_enabled=True), replace=True)
        result = self.harness.start(HarnessSpec(objective='Write docs', task_contract=CONTRACT),
            runtime_events=RuntimeEvents(on_interaction=interaction, on_finished=lambda _: done.set()))
        self.addCleanup(lambda: self.host.cancel_session(result['sessionId']))
        self.assertTrue(waiting.wait(3))
        invoked.assert_not_called()
        response = self.host.respond_to_interaction(result['sessionId'], interactions[0]['interactionId'],
            'reject', client_submit_id='reject-write')
        self.assertTrue(response['ok'])
        self.assertTrue(done.wait(3))
        invoked.assert_not_called()


if __name__ == '__main__':
    unittest.main()
