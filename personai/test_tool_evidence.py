from __future__ import annotations

import json
import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from personai.agent import sessions as agent_sessions, session_service as agent_session_service
from personai import event_bus
from personai.agent import tool_evidence
from personai.agent.host import AgentHost
from personai.agent.harness import HarnessRuntime
from personai.agent.runtime import RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.loop import ToolEvidenceError, run_tool_loop, run_tool_loop_with_fallback
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ToolEvidenceStoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp.name}))
        self.session = agent_sessions.create_session(kind="task", runtime_kind="chat_api")['id']
        self.turn = agent_sessions.start_turn(self.session)['id']

    def record(self, identity="tool-one", status="running", **fields):
        return tool_evidence.record(self.session, self.turn, {
            "executionId": identity, "callId": "provider-call", "name": "read_file",
            "round": 0, "status": status, "arguments": {"path": "notes.md"}, **fields,
        })

    def test_lifecycle_is_one_row_and_terminal_result_is_immutable(self):
        first = self.record(status="pending", executed=False)
        self.record(status="running")
        self.assertEqual(self.record(status="pending")["status"], "running")
        done = self.record(status="completed", executed=True, resultSummary="read", durationMs=12)
        late = self.record(status="failed", error="late")
        self.assertEqual(late, done)
        self.assertEqual(done['sequence'], first['sequence'])
        self.assertEqual(done['created_at'], first['created_at'])
        self.assertEqual(done['arguments'], {"path": "notes.md"})
        self.assertEqual(tool_evidence.page(self.session)['total'], 1)

    def test_durable_page_order_isolation_detail_and_cascade(self):
        for index in range(7):
            self.record(f"tool-{index}", status="completed", executed=True)
        other = agent_sessions.create_session(kind="task")['id']
        latest = HarnessRuntime().tool_executions(self.session, limit=3)
        older = tool_evidence.page(self.session, before=latest['nextBefore'], limit=3)
        oldest = tool_evidence.page(self.session, before=older['nextBefore'], limit=3)
        self.assertEqual([row['id'] for row in oldest['items'] + older['items'] + latest['items']],
                         [f"tool-{index}" for index in range(7)])
        self.assertTrue(latest['hasMore'])
        self.assertFalse(oldest['hasMore'])
        self.assertEqual(latest['total'], 7)
        self.assertEqual(tool_evidence.page(other)['items'], [])
        detail = agent_session_service.get_session_detail(self.session)
        self.assertEqual(detail['toolExecutions']['total'], 7)
        with agent_sessions.read_snapshot():
            with patch.object(agent_sessions.sqlite3, 'connect', side_effect=AssertionError('new connection')):
                self.assertEqual(tool_evidence.page(self.session)['total'], 7)
        self.assertTrue(agent_sessions.delete_session(self.session))
        self.assertEqual(tool_evidence.page(self.session)['items'], [])

    def test_turn_identity_cannot_cross_session_or_turn(self):
        other = agent_sessions.create_session(kind="task")['id']
        other_turn = agent_sessions.start_turn(other)['id']
        self.record()
        with self.assertRaises(ValueError):
            tool_evidence.record(other, self.turn, {"executionId": "wrong", "status": "running"})
        with self.assertRaises(ValueError):
            tool_evidence.record(other, other_turn, {"executionId": "tool-one", "status": "running"})

    def test_settlement_distinguishes_unstarted_from_unknown_effects(self):
        self.record('a', 'pending')
        self.record('b', 'waiting')
        self.record('c', 'running')
        self.record('d', 'completed', executed=True)
        tool_evidence.settle(self.session, turn_id=self.turn, reason='cancelled')
        items = tool_evidence.page(self.session)['items']
        self.assertEqual([item['status'] for item in items], ['cancelled', 'cancelled', 'interrupted', 'completed'])
        self.assertEqual([item['executed'] for item in items], [False, False, None, True])
        self.assertIn('可能', items[2]['error'])
        self.assertEqual(self.record('c', 'completed', executed=True)['status'], 'interrupted')

    def test_restart_recovers_running_evidence_without_replaying(self):
        self.record()
        AgentHost().recover(local_only=True)
        self.assertEqual(tool_evidence.page(self.session)['items'][0]['status'], 'interrupted')
        self.assertNotEqual(agent_sessions.get_session(self.session)['status'], 'running')

    def test_persistence_and_events_are_bounded_and_redacted_without_mutation(self):
        events = []
        self.addCleanup(event_bus.subscribe(events.append, event_types={'agent.tool.updated'}))
        arguments = {'path': 'notes.md', 'nested': {'apiKey': 'echo-secret-123'},
                     'content': 'private file body', 'bytes': b'data', 'nan': float('nan')}
        event = {'executionId': 'secure', 'name': 'read', 'status': 'completed', 'arguments': arguments,
                 'resultSummary': 'echo-secret-123 Bearer authvalue sk-abcdefgh123456\n' + 'x' * 5000,
                 'error': 'https://name:pw@example.test/?token=url-secret', 'private_reasoning': 'NOT TO SAVE'}
        row = tool_evidence.record(self.session, self.turn, event)
        serialized = json.dumps([row, events], ensure_ascii=False)
        for secret in ('echo-secret-123', 'authvalue', 'sk-abcdefgh123456', 'name:pw', 'url-secret',
                       'private file body', 'NOT TO SAVE'):
            self.assertNotIn(secret, serialized)
        self.assertEqual(arguments['nested']['apiKey'], 'echo-secret-123')
        self.assertLess(len(row['result_summary']), 1700)
        self.assertIsNone(row['arguments']['nan'])
        self.assertEqual(row['arguments']['bytes'], '[OMITTED PAYLOAD]')
        self.assertEqual(events[-1]['payload']['execution'], row)


class ToolEvidenceLoopTest(unittest.TestCase):
    def run_attempt(self, decision='approve', *, confirmation=False, handler=None, callback=None, name='write'):
        self.executed, self.events, self.requests = [], [], []
        registry = ToolRegistry()
        registry.register(ToolSpec(name='write', description='test', parameters={},
            handler=handler or (lambda args: self.executed.append(args) or 'result'),
            requires_confirmation=confirmation))

        def complete(messages, **kwargs):
            self.requests.append(list(messages))
            if len(self.requests) == 1:
                return ChatCompletionResult(tool_calls=[ToolCall('same', name, {'path': 'notes.md'})])
            return ChatCompletionResult(content='Done')

        return run_tool_loop([], registry=registry, complete_fn=complete,
            request_approval=lambda _: {'decision': decision},
            on_tool_evidence=callback or self.events.append)

    def test_success_and_original_result_returned_to_model(self):
        self.assertEqual(self.run_attempt(), 'Done')
        self.assertEqual([event['status'] for event in self.events], ['pending', 'running', 'completed'])
        self.assertEqual(len({event['executionId'] for event in self.events}), 1)
        self.assertTrue(self.events[-1]['executed'])
        self.assertGreaterEqual(self.events[-1]['durationMs'], 0)
        self.assertEqual(self.requests[-1][-1]['content'], 'result')

    def test_approval_reject_revise_cancel_do_not_execute(self):
        for decision, status in [('reject', 'rejected'), ('revise', 'skipped'), ('cancel', 'cancelled')]:
            with self.subTest(decision=decision):
                self.run_attempt(decision, confirmation=True)
                self.assertEqual(self.executed, [])
                self.assertEqual([event['status'] for event in self.events], ['pending', 'waiting', status])
                self.assertFalse(self.events[-1]['executed'])

    def test_handler_error_and_unknown_tool_are_distinct(self):
        def fail(_):
            raise ValueError('test failure')
        self.run_attempt(handler=fail)
        self.assertEqual(self.events[-1]['status'], 'failed')
        self.assertTrue(self.events[-1]['executed'])
        self.run_attempt(name='missing')
        self.assertEqual(self.events[-1]['status'], 'failed')
        self.assertFalse(self.events[-1]['executed'])

    def test_failed_start_journal_blocks_handler_and_plain_fallback(self):
        handler, fallback = Mock(), Mock()
        registry = ToolRegistry()
        registry.register(ToolSpec(name='write', description='test', parameters={}, handler=handler))
        for fail_at in ('pending', 'running'):
            with self.subTest(fail_at=fail_at):
                def evidence(event):
                    if event['status'] == fail_at:
                        raise OSError('disk unavailable')
                with self.assertRaises(ToolEvidenceError):
                    run_tool_loop_with_fallback([], registry=registry, max_rounds=3,
                        complete_fn=lambda *_a, **_k: ChatCompletionResult(tool_calls=[ToolCall('call', 'write')]),
                        stream_fn=lambda *_a, **_k: 'unused', plain_stream=fallback, on_tool_evidence=evidence)
        handler.assert_not_called()
        fallback.assert_not_called()

    def test_completion_journal_failure_does_not_retry_an_executed_tool(self):
        handler, fallback = Mock(return_value='done'), Mock()
        registry = ToolRegistry()
        registry.register(ToolSpec(name='write', description='test', parameters={}, handler=handler))
        def evidence(event):
            if event['status'] == 'completed':
                raise OSError('disk unavailable')
        with self.assertRaises(ToolEvidenceError):
            run_tool_loop_with_fallback([], registry=registry, max_rounds=3,
                complete_fn=lambda *_a, **_k: ChatCompletionResult(tool_calls=[ToolCall('call', 'write')]),
                stream_fn=lambda *_a, **_k: 'unused', plain_stream=fallback, on_tool_evidence=evidence)
        handler.assert_called_once()
        fallback.assert_not_called()

    def test_new_instruction_skips_remaining_attempt_and_preserves_tool_protocol(self):
        events, pending, calls, executed = [], [], [], []
        registry = ToolRegistry()
        def handler(_):
            executed.append(True)
            pending.append({'role': 'user', 'content': 'Stop modifying files'})
            return 'first result'
        registry.register(ToolSpec(name='write', description='test', parameters={}, handler=handler))
        def checkpoint():
            incoming = list(pending)
            pending.clear()
            return incoming
        def complete(messages, **kwargs):
            calls.append(list(messages))
            return (ChatCompletionResult(tool_calls=[ToolCall('a', 'write'), ToolCall('b', 'write')])
                    if len(calls) == 1 else ChatCompletionResult(content='Revised'))
        run_tool_loop([], registry=registry, complete_fn=complete, on_checkpoint=checkpoint,
                      on_tool_evidence=events.append)
        self.assertEqual(executed, [True])
        self.assertEqual([e['status'] for e in events if e['callId'] == 'b'], ['pending', 'skipped'])
        self.assertIn('Not executed', calls[-1][-2]['content'])
        self.assertEqual(calls[-1][-1]['role'], 'user')

    def test_reused_provider_call_ids_have_distinct_attempt_ids(self):
        events, calls = [], []
        registry = ToolRegistry()
        registry.register(ToolSpec(name='read', description='test', parameters={}, handler=lambda _: 'data'))
        def complete(*_a, **_k):
            calls.append(True)
            return (ChatCompletionResult(tool_calls=[ToolCall('repeated', 'read')])
                    if len(calls) <= 2 else ChatCompletionResult(content='Done'))
        run_tool_loop([], registry=registry, complete_fn=complete, on_tool_evidence=events.append)
        self.assertEqual(len({event['executionId'] for event in events}), 2)


class ToolEvidenceRuntimeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name}))
        self.enterContext(patch('personai.assistant_identity.build_task_prompt', return_value='Pet'))
        self.host = AgentHost()
        self.enterContext(patch('personai.agent.host._default_host', self.host))
        self.done, self.release, self.entered = threading.Event(), threading.Event(), threading.Event()
        self.events, self.calls = [], []
        self.addCleanup(event_bus.subscribe(self.events.append, event_types={'agent.tool.updated'}))
        self.addCleanup(self.cleanup_runtime)

    def cleanup_runtime(self):
        self.release.set()
        if getattr(self, 'handle', None):
            self.handle.cancel()
            self.handle.wait(3)
        self.host.clear_runtime_bindings()

    def start(self, *, blocking=False):
        registry = ToolRegistry()
        def handler(args):
            self.assertEqual(args['content'], 'full input')
            self.entered.set()
            if blocking and not self.release.wait(4):
                raise RuntimeError('release timeout')
            return 'provider-secret-value echoed'
        registry.register(ToolSpec(name='read_test', description='test', parameters={}, handler=handler))
        self.enterContext(patch('personai.tools.registry.get_default_registry', return_value=registry))
        def complete(messages, **kwargs):
            self.calls.append(list(messages))
            return (ChatCompletionResult(tool_calls=[ToolCall('call1', 'read_test', {'content': 'full input'})])
                    if len(self.calls) == 1 else ChatCompletionResult(content='Finished'))
        self.host.register_runtime_adapter(ChatApiRuntimeAdapter(complete_fn=complete,
            stream_fn=lambda *_a, **_k: 'unused', tools_enabled=True,
            resolve_default=lambda _: SimpleNamespace(api_key='provider-secret-value')), replace=True)
        result = self.host.start_agent(ASSISTANT_TARGET_ID, content='Read notes', kind='task',
            events=RuntimeEvents(on_finished=lambda _: self.done.set()))
        self.session_id = result['sessionId']
        binding = self.host._runtime_binding(self.session_id)
        self.handle = binding.handle if binding else None
        return result

    def test_real_host_records_redacted_evidence_and_new_host_reads_history(self):
        self.start()
        self.assertTrue(self.done.wait(4))
        if self.handle:
            self.assertTrue(self.handle.wait(2))
        self.assertEqual(agent_sessions.get_session(self.session_id)['status'], 'completed')
        self.assertEqual(self.calls[-1][-1]['content'], 'provider-secret-value echoed')
        self.host.clear_runtime_bindings()
        event_bus.get_event_bus().clear_history()
        with patch('personai.agent.host._default_host', AgentHost()):
            evidence = HarnessRuntime().detail(self.session_id)['toolExecutions']
        self.assertEqual(evidence['total'], 1)
        self.assertEqual(evidence['items'][0]['status'], 'completed')
        self.assertNotIn('provider-secret-value', json.dumps([evidence, self.events]))
        self.assertNotIn('full input', json.dumps([evidence, self.events]))

    def test_cancellation_marks_inflight_unknown_and_ignores_late_result(self):
        self.start(blocking=True)
        self.assertTrue(self.entered.wait(2))
        self.assertTrue(self.host.cancel_session(self.session_id)['ok'])
        self.release.set()
        self.assertTrue(self.handle.wait(3))
        self.assertTrue(self.done.wait(2))
        row = tool_evidence.page(self.session_id)['items'][0]
        self.assertEqual(row['status'], 'interrupted')
        self.assertIsNone(row['executed'])
        self.assertEqual(agent_sessions.get_session(self.session_id)['status'], 'cancelled')

    def test_cleanup_failure_does_not_leave_session_running(self):
        with patch.object(tool_evidence, 'settle', side_effect=OSError('cleanup failure')):
            self.start()
            self.assertTrue(self.done.wait(4))
        self.assertEqual(agent_sessions.get_session(self.session_id)['status'], 'completed')

    def test_host_journal_failure_stops_task_before_tool_handler(self):
        with patch.object(tool_evidence, 'record', side_effect=OSError('disk unavailable')):
            self.start()
            self.assertTrue(self.done.wait(4))
        self.assertFalse(self.entered.is_set())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(agent_sessions.get_session(self.session_id)['status'], 'failed')

    def test_protocol_reply_fails_session_without_losing_completed_search_evidence(self):
        # Exercise both budget finalization and exception fallback through the
        # real Host/runtime/SQLite chain; no network or production task data.
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                self.done.clear()
                executed, requests, summaries, deltas, errors, answers = [], [], [], [], [], []
                registry = ToolRegistry()
                registry.register(ToolSpec(
                    name='web_search', description='search', parameters={},
                    handler=lambda _: executed.append(True) or '四川资料 https://example.test/sc',
                ))

                def complete(messages, **kwargs):
                    requests.append(list(messages))
                    if fallback and len(requests) == 2:
                        raise TimeoutError('simulated tool endpoint timeout')
                    return ChatCompletionResult(tool_calls=[ToolCall('search', 'web_search')])

                def stream(messages, **kwargs):
                    summaries.append(list(messages))
                    raw = '<｜｜DSML｜｜tool_calls><｜｜DSML｜｜invoke name="web_fetch">'
                    for piece in raw:
                        if kwargs.get('on_delta'):
                            kwargs['on_delta'](piece)
                    return raw

                self.host.register_runtime_adapter(ChatApiRuntimeAdapter(
                    complete_fn=complete, stream_fn=stream, tools_enabled=True,
                    resolve_default=lambda _: SimpleNamespace(api_key='fake-test-key'),
                ), replace=True)
                with (
                    patch('personai.tools.registry.get_default_registry', return_value=registry),
                    patch('personai.tools.policy.load_tools_config',
                          return_value=ToolsConfig(max_rounds=2 if fallback else 1)),
                ):
                    result = self.host.start_agent(
                        ASSISTANT_TARGET_ID, content='2027 年四川专升本资料', kind='task',
                        events=RuntimeEvents(on_delta=deltas.append, on_error=errors.append,
                                             on_message=answers.append,
                                             on_finished=lambda _: self.done.set()),
                    )
                    session_id = result['sessionId']
                    binding = self.host._runtime_binding(session_id)
                    self.handle = binding.handle if binding else None
                    self.assertTrue(self.done.wait(4))
                    if self.handle:
                        self.assertTrue(self.handle.wait(2))
                self.assertEqual(agent_sessions.get_session(session_id)['status'], 'failed')
                evidence = tool_evidence.page(session_id)
                self.assertEqual(evidence['total'], 1)
                self.assertEqual(evidence['items'][0]['status'], 'completed')
                self.assertTrue(evidence['items'][0]['executed'])
                self.assertEqual(executed, [True])
                self.assertEqual(len(requests), 2 if fallback else 1)
                self.assertEqual(len(summaries), 1)
                self.assertIn('https://example.test/sc', str(summaries[0]))
                self.assertEqual(deltas, [])
                self.assertEqual(answers, [])
                self.assertTrue(any('未生成有效答复' in error for error in errors))


if __name__ == '__main__':
    unittest.main()
