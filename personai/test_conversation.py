"""Real Host/SQLite conversation integration with fake models and no devices."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from personai.agent import sessions as agent_sessions
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeAdapterRegistry, RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.conversation import ConversationService
from personai.desktop.conversation import DesktopConversation, request_desktop_confirmation
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ConversationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name, 'PERSONAI_DECISION_ENABLED': '0'})
        env.start()
        self.addCleanup(env.stop)
        persona = patch('personai.prompt_builder.build_system_prompt',
                        side_effect=lambda **kw: 'pet persona: ' + kw['user_message'])
        persona.start()
        self.addCleanup(persona.stop)
        self.requests = []

    def make_chat(self, *, stream=None, complete=None, tools=False):
        def default_stream(messages, **kwargs):
            self.requests.append([dict(m) for m in messages])
            kwargs['on_delta']('answer')
            return 'answer'
        registry = RuntimeAdapterRegistry()
        registry.register(ChatApiRuntimeAdapter(
            stream_fn=stream or default_stream, complete_fn=complete,
            resolve_default=lambda _: SimpleNamespace(api_key='test-secret'), tools_enabled=tools))
        host = AgentHost(runtime_registry=registry)
        self.addCleanup(host.clear_runtime_bindings)
        return DesktopConversation(service=ConversationService(host=host)), host

    def run_chat(self, chat, content='hello', **options):
        defaults = dict(cancel_event=threading.Event(), on_delta=lambda _: None,
                        notify_confirmation=lambda *_: self.fail('unexpected confirmation'))
        return chat.run(content, **(defaults | options))

    def start_worker(self, chat, **options):
        cancel = options.pop('cancel_event', threading.Event())
        output = {}
        def work():
            try:
                output['result'] = self.run_chat(chat, cancel_event=cancel, **options)
            except Exception as exc:
                output['error'] = exc
        thread = threading.Thread(target=work)
        thread.start()
        def cleanup():
            cancel.set()
            thread.join(3)
        self.addCleanup(cleanup)
        return thread, output, cancel

    def test_multiple_turns_share_identity_history_and_persistent_records(self):
        chat, host = self.make_chat()
        self.assertEqual(self.run_chat(chat), ('answer', False))
        sid = chat.session_id
        self.assertEqual(self.run_chat(chat, 'follow up'), ('answer', False))
        self.assertEqual(chat.session_id, sid)
        session = host.get_session(sid)
        self.assertEqual(session['agent_target_id'], ASSISTANT_TARGET_ID)
        self.assertEqual(session['kind'], 'chat')
        self.assertEqual(session['status'], 'completed')
        from personai.agent.auto_evaluation import reviewable
        self.assertEqual(reviewable(session), (False, 'unsupported_session_type'))
        self.assertEqual([m['content'] for m in self.requests[1][1:]], ['hello', 'answer', 'follow up'])
        self.assertNotIn('委托执行约定', self.requests[0][0]['content'])
        self.assertEqual(len(agent_sessions.list_messages(sid)), 4)
        from personai.agent.session_service import acceptance_state
        self.assertEqual(acceptance_state({'kind': 'chat', 'status': 'completed'}), '')

    def test_desktop_and_qq_have_separate_sessions_but_same_core(self):
        chat, host = self.make_chat()
        self.run_chat(chat, 'desktop secret')
        done = threading.Event()
        qq = chat.service.start('qq message', channel='qq',
            events=RuntimeEvents(on_finished=lambda _: done.set()))
        self.assertTrue(done.wait(3))
        self.assertNotEqual(qq['sessionId'], chat.session_id)
        self.assertEqual(qq['targetId'], ASSISTANT_TARGET_ID)
        self.assertNotIn('desktop secret', str(self.requests[-1]))
        self.assertNotIn('委托执行约定', self.requests[-1][0]['content'])

    def test_failed_retry_is_one_new_prompt_not_duplicate_context(self):
        attempts = []
        def stream(messages, **kwargs):
            attempts.append(messages)
            if len(attempts) == 1:
                raise RuntimeError('simulated failure')
            return 'retried'
        chat, host = self.make_chat(stream=stream)
        with self.assertRaisesRegex(RuntimeError, 'simulated failure'):
            self.run_chat(chat, 'retry this')
        sid = chat.session_id
        self.assertEqual(host.get_session(sid)['status'], 'failed')
        self.assertEqual(self.run_chat(chat, 'retry this'), ('retried', False))
        self.assertEqual([m['content'] for m in attempts[1][1:]], ['retry this'])
        self.assertEqual(len(agent_sessions.list_turns(sid)), 2)
        self.assertTrue(any(m['kind'] == 'error' for m in agent_sessions.list_messages(sid)))

    def test_expression_format_can_change_without_losing_history(self):
        calls = []
        def stream(messages, **kwargs):
            calls.append(messages)
            return '[开心] hello'
        chat, _ = self.make_chat(stream=stream)
        with patch('personai.emotion.emotion_instruction', return_value='EXPRESSION FORMAT'):
            self.run_chat(chat, emotion_enabled=True)
            self.run_chat(chat, 'next', emotion_enabled=False)
        self.assertIn('EXPRESSION FORMAT', calls[0][0]['content'])
        self.assertNotIn('EXPRESSION FORMAT', calls[1][0]['content'])
        self.assertEqual(calls[1][2]['content'], 'hello')

    def test_reset_and_deleted_archive_start_fresh_context(self):
        chat, host = self.make_chat()
        self.run_chat(chat)
        first = chat.session_id
        chat.reset()
        self.run_chat(chat, 'fresh')
        self.assertNotEqual(chat.session_id, first)
        self.assertIsNotNone(host.get_session(first))
        self.assertEqual([m['content'] for m in self.requests[-1][1:]], ['fresh'])
        deleted = chat.session_id
        self.assertTrue(agent_sessions.delete_session(deleted))
        self.run_chat(chat, 'after deletion')
        self.assertNotEqual(chat.session_id, deleted)
        self.assertEqual([m['content'] for m in self.requests[-1][1:]], ['after deletion'])

    def test_long_conversation_uses_latest_messages_not_first_page(self):
        chat, host = self.make_chat()
        session = host.create_session(kind='chat', agent_target_id=ASSISTANT_TARGET_ID,
            runtime_kind='chat_api', harness_spec={'conversation': {'channel': 'desktop'}})
        chat.session_id = session['id']
        # Bulk fixture creates a conversation longer than the old 500-row page.
        with agent_sessions._connect() as conn:
            conn.executemany('''INSERT INTO agent_messages
                (id, session_id, version, role, kind, content, status, created_at)
                VALUES (?, ?, ?, ?, 'message', ?, 'completed', '2026-09-24')''',
                [(f'm{i}', session['id'], i + 1, 'user' if i % 2 == 0 else 'assistant', f'old-{i}')
                 for i in range(520)])
        with patch('personai.agent.conversation.load_app_config', return_value={'chatHistoryMaxMessages': 4}):
            self.run_chat(chat, 'newest')
        self.assertEqual([m['content'] for m in self.requests[-1][1:]], ['old-518', 'old-519', 'newest'])
        self.assertEqual(agent_sessions.message_stats(session['id'])['messageCount'], 522)

    def test_cancelled_provider_cannot_publish_into_next_turn(self):
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()
        calls, deltas = [], []
        def stream(messages, **kwargs):
            calls.append(messages)
            if len(calls) == 1:
                entered.set()
                release.wait(3)
                kwargs['on_delta']('late old text')
                exited.set()
                return 'late old final'
            kwargs['on_delta']('new text')
            return 'new final'
        self.addCleanup(release.set)
        chat, host = self.make_chat(stream=stream)
        thread, output, cancel = self.start_worker(chat, on_delta=deltas.append)
        self.assertTrue(entered.wait(3))
        cancel.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(output.get('result'), ('', True), output)
        self.assertEqual(self.run_chat(chat, 'new turn', on_delta=deltas.append), ('new final', False))
        release.set()
        self.assertTrue(exited.wait(3))
        self.assertEqual(deltas, ['new text'])
        self.assertEqual(host.get_session(chat.session_id)['status'], 'completed')
        self.assertNotIn('late old final', str(agent_sessions.list_messages(chat.session_id)))

    def tool_chat(self, executed):
        registry = ToolRegistry()
        registry.register(ToolSpec('test_action', 'test action', {},
            lambda _: executed.append(True) or 'finished', requires_confirmation=True))
        lookup = patch('personai.tools.registry.get_default_registry', return_value=registry)
        lookup.start()
        self.addCleanup(lookup.stop)
        policy = patch('personai.tools.policy.load_tools_config', return_value=ToolsConfig(max_rounds=1))
        policy.start()
        self.addCleanup(policy.stop)
        return self.make_chat(tools=True,
            complete=lambda *_a, **_k: ChatCompletionResult(tool_calls=[ToolCall('c1', 'test_action')]))

    def test_approval_goes_through_host_and_keeps_tool_evidence(self):
        executed, pending = [], []
        chat, host = self.tool_chat(executed)
        def confirm(interaction, box, event):
            pending.extend(host.list_pending_interactions(session_id=chat.session_id))
            box['approval'] = {'decision': 'approve'}
            event.set()
        self.assertEqual(self.run_chat(chat, notify_confirmation=confirm), ('answer', False))
        self.assertEqual(executed, [True])
        self.assertEqual(len(pending), 1)
        from personai.agent import tool_evidence
        self.assertIn('test_action', str(tool_evidence.page(chat.session_id)))
        self.assertTrue(any(m['kind'] == 'interaction_response' for m in agent_sessions.list_messages(chat.session_id)))

    def test_rejection_does_not_execute(self):
        executed = []
        chat, _ = self.tool_chat(executed)
        def confirm(_interaction, box, event):
            box['approval'] = {'decision': 'reject'}
            event.set()
        self.run_chat(chat, notify_confirmation=confirm)
        self.assertEqual(executed, [])

    def test_cancelling_while_waiting_expires_ui_and_executes_nothing(self):
        executed, boxes = [], []
        waiting = threading.Event()
        chat, host = self.tool_chat(executed)
        def confirm(_interaction, box, _event):
            boxes.append(box)
            waiting.set()
        thread, output, cancel = self.start_worker(chat, notify_confirmation=confirm)
        self.assertTrue(waiting.wait(3))
        cancel.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(output.get('result'), ('', True), output)
        self.assertTrue(boxes[0]['expired'])
        self.assertEqual(executed, [])
        self.assertEqual(host.list_pending_interactions(session_id=chat.session_id), [])

    def test_confirmation_resolved_in_workspace_expires_desktop_prompt(self):
        executed, boxes = [], []
        chat, host = self.tool_chat(executed)
        def confirm(interaction, box, _event):
            boxes.append(box)
            result = host.respond_to_interaction(chat.session_id, interaction['interactionId'],
                'reject', client_submit_id='workspace-confirmation')
            self.assertTrue(result['ok'])
        self.assertEqual(self.run_chat(chat, notify_confirmation=confirm), ('answer', False))
        self.assertTrue(boxes[0]['expired'])
        self.assertEqual(executed, [])

    def test_voice_confirmation_timeout_rejects_and_marks_ui_expired(self):
        boxes = []
        with patch('personai.tools.policy.load_selfconfig_config',
                   return_value=SimpleNamespace(confirm_timeout_seconds=0.01)):
            response = request_desktop_confirmation({'action': {'name': 'test_action'}},
                notify=lambda _p, b, _e: boxes.append(b), via_voice=True, should_stop=lambda: False)
        self.assertEqual(response['decision'], 'reject')
        self.assertTrue(boxes[0]['expired'])
        self.assertTrue(boxes[0]['timeout'])


if __name__ == '__main__':
    unittest.main()
