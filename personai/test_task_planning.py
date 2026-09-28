from __future__ import annotations

import json
import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject, Signal
from personai.agent import sessions as agent_sessions
from personai import task_service
from personai.agent import planning as plans
from personai import workspace_tasks
from personai.agent.harness import HarnessRuntime, HarnessSpec
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.desktop.task_window import _TaskCanvasBridge
from personai.desktop.workspace_manager import WorkspaceManager
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class Window(QObject):
    finished = Signal(int)


class PlanningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name}))
        self.enterContext(patch('personai.assistant_identity.build_task_prompt', return_value='Pet identity'))
        self.host = AgentHost()
        self.enterContext(patch('personai.agent.host._default_host', self.host))
        self.addCleanup(self.host.clear_runtime_bindings)
        self.manager = WorkspaceManager()
        self.window = Window()
        self.bridge = _TaskCanvasBridge(self.manager, self.window)
        self.addCleanup(self.bridge._cleanup)
        self.addCleanup(self.manager.shutdown)

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            threading.Event().wait(.005)
        self.fail('Timed out waiting for planning/runtime')

    def create(self):
        response = json.loads(self.bridge.createPlannedTask('Write guide', 'Only docs',
            json.dumps({'constraints': 'Never delete', 'acceptanceCriteria': ['Usage guide']})))
        self.assertTrue(response['result']['ok'])
        return response['result']['taskId']

    def generate(self, tid, revision=0, feedback='', text='Plan v1: write usage guide'):
        plans.request(tid, revision, feedback, complete=lambda _: text)
        self.wait(lambda: not plans.view(task_service.get_task(tid))['workerActive'])
        return task_service.get_task(tid)['planReview']

    def test_optional_direct_tasks_and_create_validation(self):
        self.assertNotIn('planReview', task_service.create_task('Direct'))
        self.assertFalse(json.loads(self.bridge.createPlannedTask('', '', '{}'))['result']['ok'])
        self.assertFalse(json.loads(self.bridge.createPlannedTask('T', '', '{bad'))['result']['ok'])
        tid = self.create()
        self.assertFalse(self.manager.start_canvas_task(tid))
        json.loads(self.bridge.startTask(tid))
        self.assertEqual(agent_sessions.list_sessions(), [])
        with self.assertRaises(ValueError):
            HarnessRuntime().start(HarnessSpec(objective='Write guide\n\nOnly docs', workspace_id=tid))
        from personai.assistant_identity import ASSISTANT_TARGET_ID
        with self.assertRaises(ValueError):
            self.host.start_agent(ASSISTANT_TARGET_ID, content='Write guide', workspace_id=tid)

    def test_no_tools_until_approval_and_plan_survives_reload(self):
        tid = self.create()
        seen = []
        with patch('personai.provider_client.complete_chat', side_effect=lambda messages, **kwargs: seen.append((messages, kwargs)) or 'Step 1: guide'):
            plans.request(tid, 0)
            self.wait(lambda: not plans.view(task_service.get_task(tid))['workerActive'])
        self.assertEqual(len(seen), 1)
        self.assertNotIn('tools', seen[0][1])
        self.assertIn('Pet identity', seen[0][0][0]['content'])
        self.assertIn('Never delete', seen[0][0][-1]['content'])
        self.assertEqual(agent_sessions.list_sessions(), [])
        reopened = WorkspaceManager().task_overview()[0]['planReview']
        self.assertEqual(reopened['status'], 'review')
        self.assertEqual(reopened['content'], 'Step 1: guide')

    def test_revision_feedback_history_and_stale_approval(self):
        tid = self.create()
        self.generate(tid)
        received = []
        plans.request(tid, 1, 'Include examples', complete=lambda m: received.append(m) or 'Plan v2')
        self.wait(lambda: not plans.view(task_service.get_task(tid))['workerActive'])
        plan = task_service.get_task(tid)['planReview']
        self.assertEqual(plan['revision'], 2)
        self.assertEqual(plan['history'][0]['content'], 'Plan v1: write usage guide')
        self.assertIn('Include examples', received[0][-1]['content'])
        with self.assertRaises(ValueError):
            plans.approve(tid, 1)
        task_service.update_task(tid, desc='Different scope')
        self.assertEqual(plans.view(task_service.get_task(tid))['status'], 'stale')
        with self.assertRaises(ValueError):
            plans.approve(tid, 2)
        self.assertFalse(self.manager.start_canvas_task(tid))

    def test_cancel_delete_and_late_result_never_resurrect(self):
        for deleted in (False, True):
            tid = self.create()
            entered, release = threading.Event(), threading.Event()
            def complete(_):
                entered.set()
                release.wait(3)
                return 'Late plan'
            plans.request(tid, 0, complete=complete)
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ValueError):
                plans.request(tid, 1, complete=complete)
            plans.cancel(tid, 1)
            if deleted:
                task_service.remove_task(tid)
            release.set()
            self.wait(lambda: plans._key(tid) not in plans._active)
            if deleted:
                self.assertIsNone(task_service.get_task(tid))
            else:
                self.assertEqual(task_service.get_task(tid)['planReview']['status'], 'cancelled')
            self.assertEqual(agent_sessions.list_sessions(), [])

    def test_edit_during_generation_invalidates_reply(self):
        tid = self.create()
        def complete(_):
            task_service.update_task(tid, title='Edited')
            return 'Old plan'
        plans.request(tid, 0, complete=complete)
        self.wait(lambda: not plans.view(task_service.get_task(tid))['workerActive'])
        self.assertEqual(plans.view(task_service.get_task(tid))['status'], 'stale')

    def test_restart_interrupted_and_consumed_claim_not_replayed(self):
        tid = self.create()
        plans._change(tid, lambda task: task['planReview'].update(status='generating', revision=1))
        self.assertEqual(WorkspaceManager().task_overview()[0]['planReview']['status'], 'interrupted')
        self.generate(tid, 1)
        plans.approve(tid, 2)
        self.assertFalse(WorkspaceManager().start_canvas_task(tid))
        with self.assertRaises(ValueError):
            plans.approve(tid, 2)
        with self.assertRaises(ValueError):
            plans.request(tid, 2)

    def test_provider_failure_and_invalid_plan_fail_closed(self):
        for text in ('', 'x' * 16001, None):
            tid = self.create()
            self.generate(tid, text=text)
            self.assertEqual(task_service.get_task(tid)['planReview']['status'], 'error')
            with self.assertRaises(ValueError):
                plans.approve(tid, 1)
        tid = self.create()
        plans.request(tid, 0, complete=Mock(side_effect=RuntimeError('secret-api-key')))
        self.wait(lambda: not plans.view(task_service.get_task(tid))['workerActive'])
        self.assertNotIn('secret-api-key', json.dumps(task_service.get_task(tid)))

    def test_approval_uses_saved_plan_once_and_followup_retains_it(self):
        tid = self.create()
        self.generate(tid)
        seen = []
        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(stream_fn=lambda m, **k: seen.append(m) or 'Done',
            resolve_default=lambda _: object(), tools_enabled=False), replace=True)
        response = json.loads(self.bridge.reviewTaskPlan(tid, 1, 'approve', ''))
        self.assertTrue(response['result']['ok'])
        self.wait(lambda: task_service.get_task(tid)['status'] == 'done')
        sessions = agent_sessions.list_sessions()
        self.assertEqual(len(sessions), 1)
        sid = sessions[0]['id']
        spec = agent_sessions.get_harness_spec(sid)
        self.assertEqual(spec['approvedPlan']['content'], 'Plan v1: write usage guide')
        self.assertIn('Plan v1: write usage guide', seen[0][0]['content'])
        self.assertFalse(json.loads(self.bridge.reviewTaskPlan(tid, 1, 'approve', ''))['result']['ok'])
        self.assertFalse(self.manager.start_canvas_task(tid))
        done = threading.Event()
        self.host.send_input(sid, 'Clarify', events=RuntimeEvents(on_finished=lambda _: done.set()))
        self.assertTrue(done.wait(3))
        self.assertIn('Plan v1: write usage guide', seen[1][0]['content'])
        self.assertEqual(len(agent_sessions.list_sessions()), 1)
        rework = json.loads(self.bridge.createReworkTask(sid, 'Add examples'))
        self.assertTrue(rework['result']['ok'])
        new_task = task_service.get_task(rework['result']['taskId'])
        self.assertEqual(new_task['planReview'], {'status': 'pending', 'revision': 0})
        self.assertFalse(self.manager.start_canvas_task(new_task['id']))

    def test_plan_approval_does_not_approve_tools(self):
        tid = self.create()
        self.generate(tid)
        registry, handler, calls = ToolRegistry(), Mock(return_value='wrote'), []
        registry.register(ToolSpec(name='write', description='Test', parameters={}, handler=handler, requires_confirmation=True))
        self.enterContext(patch('personai.tools.registry.get_default_registry', return_value=registry))
        def complete(*a, **k):
            calls.append(True)
            return ChatCompletionResult(tool_calls=[ToolCall('one', 'write')]) if len(calls) == 1 else ChatCompletionResult(content='Done')
        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(complete_fn=complete, stream_fn=lambda *a, **k: '',
            resolve_default=lambda _: object(), tools_enabled=True), replace=True)
        self.manager.approve_canvas_plan(tid, 1)
        self.wait(lambda: bool(agent_sessions.list_sessions()))
        sid = agent_sessions.list_sessions()[0]['id']
        self.wait(lambda: bool(HarnessRuntime().detail(sid)['pendingInteractions']))
        handler.assert_not_called()
        self.host.cancel_session(sid)
        self.wait(lambda: agent_sessions.get_session(sid)['status'] == 'cancelled')

    def test_parallel_approval_and_harness_gate_use_saved_objective(self):
        tid = self.create()
        self.generate(tid)
        barrier, accepted = threading.Barrier(2), []
        def approve():
            barrier.wait()
            try:
                plans.approve(tid, 1)
                accepted.append(True)
            except ValueError:
                accepted.append(False)
        workers = [threading.Thread(target=approve) for _ in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join(3)
        self.assertEqual(sorted(accepted), [False, True])
        task = task_service.get_task(tid)
        with self.assertRaises(ValueError):
            HarnessRuntime().start(HarnessSpec(objective='Do something else', workspace_id=tid,
                approved_plan=plans.approved_snapshot(task)))
        self.assertEqual(agent_sessions.list_sessions(), [])

    def test_deleted_source_and_mutated_plan_cannot_launch(self):
        tid = self.create()
        self.generate(tid)
        task = plans.approve(tid, 1)
        snapshot = plans.approved_snapshot(task)
        snapshot['content'] = 'Unreviewed replacement'
        with self.assertRaises(ValueError):
            plans.claim_execution(tid, snapshot, objective='Write guide\n\nOnly docs', contract=task['taskContract'])
        task_service.remove_task(tid)
        with self.assertRaises(ValueError):
            plans.claim_execution(tid, plans.approved_snapshot(task))

    def test_planning_is_bounded_and_long_feedback_rejected(self):
        with self.assertRaises(ValueError):
            plans.request(self.create(), 0, 'x' * 2001)
        gates = [threading.Event(), threading.Event()]
        ids = [self.create(), self.create()]
        try:
            for tid, gate in zip(ids, gates):
                plans.request(tid, 0, complete=lambda _, g=gate: g.wait(3) or 'Plan')
            with self.assertRaises(ValueError):
                plans.request(self.create(), 0)
        finally:
            for gate in gates: gate.set()
            self.wait(lambda: not plans._active)


if __name__ == '__main__':
    unittest.main()
