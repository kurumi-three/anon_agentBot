"""Real management API/SQLite; fake remote models, no devices or external calls."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from personai.agent import sessions as agent_sessions
from personai.memory import recall as conversation_memory, embeddings as memory_embeddings, store as memory_store
from personai.agent.api import create_agent_api_app
from personai.agent.host import AgentHost
from personai.assistant_identity import ASSISTANT_TARGET_ID


class AdminExperienceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(patch.dict(os.environ, PERSONAI_DATA_DIR=temporary.name, PERSONAI_DECISION_ENABLED='0'))
        host = AgentHost()
        self.addCleanup(host.clear_runtime_bindings)
        self.token = 'isolated-experience-token-at-least-32-characters'
        self.client = self.enterContext(TestClient(create_agent_api_app(api_token=self.token, host=host)))
        self.headers = {'Authorization': 'Bearer ' + self.token}

    def request(self, method, path, **kwargs):
        return self.client.request(method, '/api/v1/admin' + path, headers=self.headers, **kwargs)

    def data(self, method, path, **kwargs):
        response = self.request(method, path, **kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def provider(self):
        settings = self.data('GET', '/settings')
        saved = self.data('PUT', '/providers', json={'revision': settings['revision'], 'name': 'Test service',
            'baseUrl': 'http://127.0.0.1:11434/v1', 'model': 'chat-model', 'credential': 'test-private-credential'})
        return {'id': saved['providers'][0]['id'], 'revision': saved['revision'],
                'baseUrl': 'http://127.0.0.1:11434/v1', 'model': 'chat-model', 'operation': 'test'}

    def session(self, channel='desktop', scope='project-a', title='测试对话'):
        return agent_sessions.create_session(kind='chat', title=title, workspace_id=scope,
            agent_target_id=ASSISTANT_TARGET_ID, runtime_kind='chat-api', harness_spec={'conversation': {'channel': channel}})['id']

    def episode(self, session, turn='fixture-turn', channel='desktop', scope='project-a', user='云南旅行住洱海边'):
        memory_store.insert(session_id=session, turn_id=turn, channel=channel, scope=scope,
            created_at='2026-09-01T00:00:00.000Z', user_text=user, assistant_text='确认旅行计划')

    def test_new_endpoints_require_auth_and_validate_inputs(self):
        for method, path in [('GET', '/memories/sessions'), ('POST', '/memories/preview'),
                             ('GET', '/memories/source/x'), ('POST', '/providers/check')]:
            self.assertEqual(self.client.request(method, '/api/v1/admin' + path).status_code, 401)
        self.assertEqual(self.request('POST', '/providers/check', json={'operation': 'models', 'baseUrl': 'file:///x'}).status_code, 422)
        self.assertEqual(self.request('POST', '/memories/preview', json={'sessionId': 'x', 'query': '  '}).status_code, 422)

    def test_draft_probe_does_not_save_and_never_echoes_model_text(self):
        before = self.data('GET', '/settings')
        with patch('personai.provider_client.complete_chat', return_value='test-private-credential') as complete:
            result = self.data('POST', '/providers/check', json={'operation': 'test', 'baseUrl': 'http://127.0.0.1:11434',
                'model': 'unsaved', 'credential': 'test-private-credential'})
        self.assertTrue(result['ok'])
        self.assertNotIn('test-private-credential', json.dumps(result))
        self.assertEqual(complete.call_args.kwargs['config'].base_url, 'http://127.0.0.1:11434/v1')
        self.assertEqual(complete.call_args.kwargs['config'].model, 'unsaved')
        self.assertEqual(complete.call_args.kwargs['retries'], 0)
        self.assertEqual(before, self.data('GET', '/settings'))

    def test_saved_key_is_reused_only_for_same_address_and_current_revision(self):
        body = self.provider()
        with patch('personai.provider_client.complete_chat', return_value='OK') as complete:
            self.assertTrue(self.data('POST', '/providers/check', json=body)['ok'])
            self.assertEqual(complete.call_args.kwargs['config'].api_key, 'test-private-credential')
            complete.reset_mock()
            self.assertEqual(self.request('POST', '/providers/check', json={**body, 'baseUrl': 'https://new.invalid'}).status_code, 422)
            self.assertEqual(self.request('POST', '/providers/check', json={**body, 'revision': 'a' * 64}).status_code, 409)
            complete.assert_not_called()

    def test_models_are_deduplicated_and_credentials_never_redirected(self):
        body = self.provider()
        calls = []
        def respond(request):
            calls.append(request)
            return httpx.Response(200, json={'data': [{'id': 'b'}, {'id': 'a'}, {'id': 'a'}, {'bad': 'x'}]})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client, patch('personai.admin.experience.httpx.stream', side_effect=client.stream):
            result = self.data('POST', '/providers/check', json={**body, 'operation': 'models', 'model': ''})
        self.assertEqual(result['models'], ['a', 'b'])
        self.assertEqual(str(calls[0].url), 'http://127.0.0.1:11434/v1/models')
        self.assertEqual(calls[0].headers['Authorization'], 'Bearer test-private-credential')
        calls.clear()
        def redirect(request):
            calls.append(request)
            return httpx.Response(302, headers={'Location': 'https://other.invalid/models'})
        with httpx.Client(transport=httpx.MockTransport(redirect)) as client, patch('personai.admin.experience.httpx.stream', side_effect=client.stream):
            result = self.data('POST', '/providers/check', json={**body, 'operation': 'models'})
        self.assertFalse(result['ok'])
        self.assertEqual(len(calls), 1)

    def test_remote_errors_are_safe_and_failed_checks_remain_failures(self):
        body = self.provider()
        for error in [RuntimeError('Provider request failed: 401 test-private-credential'), httpx.ReadTimeout('secret url')]:
            with patch('personai.provider_client.complete_chat', side_effect=error):
                result = self.data('POST', '/providers/check', json=body)
            self.assertFalse(result['ok'])
            self.assertNotIn('test-private-credential', json.dumps(result))
            self.assertNotIn('secret url', json.dumps(result))
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b'x' * 1_000_001))) as client, patch('personai.admin.experience.httpx.stream', side_effect=client.stream):
            self.assertEqual(self.request('POST', '/providers/check', json={**body, 'operation': 'models'}).status_code, 422)

    def test_preview_matches_production_budget_and_scope_without_network(self):
        sid = self.session()
        self.episode(sid)
        self.episode(sid, 'duplicate')
        self.episode(self.session(scope='other'), 'other-turn', scope='other')
        self.episode(self.session(channel='qq', scope='qq:1:2'), 'qq-turn', channel='qq', scope='qq:1:2')
        before = memory_store.count()
        with patch('personai.memory.embeddings.embed') as embed:
            result = self.data('POST', '/memories/preview', json={'sessionId': sid, 'query': '云南旅行住哪里'})
            with conversation_memory.runtime_context(sid, {'channel': 'desktop'}):
                context = conversation_memory.context_for_turn('云南旅行住哪里', sid)
            embed.assert_not_called()
        self.assertEqual(result['items'], [json.loads(line) for line in context.splitlines() if line.startswith('{')])
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['scope'], 'project-a')
        self.assertLessEqual(result['contextCharacters'], conversation_memory.MAX_CONTEXT_CHARS)
        self.assertEqual(memory_store.count(), before)

    def test_short_term_exclusion_and_deleted_source(self):
        sid = self.session()
        turn = agent_sessions.start_turn(sid)
        agent_sessions.append_message(sid, role='user', kind='message', content='云南旅行住洱海边', turn_id=turn['id'])
        agent_sessions.append_message(sid, role='assistant', kind='response', content='原始回复', turn_id=turn['id'])
        agent_sessions.finish_turn(turn['id'])
        self.episode(sid, turn['id'])
        result = self.data('POST', '/memories/preview', json={'sessionId': sid, 'query': '云南旅行'})
        self.assertEqual(result['items'], [])
        source = self.data('GET', '/memories/source/' + turn['id'])
        self.assertTrue(source['available'])
        self.assertEqual(source['messages'][-1]['text'], '原始回复')
        self.assertEqual(source['memory']['assistant'], '确认旅行计划')
        memory_store.forget(turn['id'])
        self.assertEqual(self.request('GET', '/memories/source/' + turn['id']).status_code, 422)

    def test_missing_archive_and_disabled_recall_are_explained(self):
        sid = self.session()
        self.episode(sid)
        self.assertFalse(self.data('GET', '/memories/source/fixture-turn')['available'])
        settings = self.data('GET', '/config/recall')
        self.data('PUT', '/config/recall', json={'revision': settings['revision'], 'values': {**settings['values'], 'enabled': False}})
        result = self.data('POST', '/memories/preview', json={'sessionId': sid, 'query': '云南旅行'})
        self.assertEqual(result['items'], [])
        self.assertIn('关闭', result['status'])

    def test_task_sessions_are_not_offered_or_accepted(self):
        sid = self.session()
        task = agent_sessions.create_session(kind='task', title='Not a conversation')
        sessions = self.data('GET', '/memories/sessions')['items']
        self.assertEqual([row['id'] for row in sessions], [sid])
        self.assertEqual(self.request('POST', '/memories/preview', json={'sessionId': task['id'], 'query': 'test'}).status_code, 422)

    def test_setting_feedback_reports_restart_requirements(self):
        for section in ('speech', 'appearance'):
            self.assertIn('重启', self.data('GET', '/config/' + section)['applyHint'])
        self.assertIn('显式接口调用', self.data('GET', '/config/decision')['applyHint'])
        self.assertIn('下次启动', self.data('GET', '/config/execution')['applyHint'])

    def test_synthesizing_voice_is_busy_and_cannot_start_another_preview(self):
        from personai.admin import desktop as admin_desktop
        with patch.object(admin_desktop, '_desktop_count', 1), patch.object(admin_desktop, '_previews', {'p': {'state': 'synthesizing'}}), patch.object(admin_desktop.event_bus, 'publish') as publish:
            with self.assertRaisesRegex(ValueError, '已有试听'):
                admin_desktop.preview_voice('第二段试听')
            publish.assert_not_called()


if __name__ == '__main__':
    unittest.main()
