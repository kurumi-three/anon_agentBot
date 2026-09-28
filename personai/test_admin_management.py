"""Regression for settings and memory after retiring the native settings UI."""
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from personai.memory import store as memory_store
from personai.agent.api import create_agent_api_app
from personai.agent.host import AgentHost


class AdminManagementTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        env = patch.dict(os.environ, PERSONAI_DATA_DIR=temporary.name, PERSONAI_DECISION_ENABLED='0')
        env.start()
        self.addCleanup(env.stop)
        host = AgentHost()
        self.addCleanup(host.clear_runtime_bindings)
        self.token = 'isolated-admin-test-token-at-least-32-characters'
        self.client = self.enterContext(TestClient(create_agent_api_app(api_token=self.token, host=host)))
        self.headers = {'Authorization': 'Bearer ' + self.token}

    def request(self, method, path, **kwargs):
        return self.client.request(method, '/api/v1/admin' + path, headers=self.headers, **kwargs)

    def get(self, path):
        response = self.request('GET', path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def test_management_pages_load_and_require_auth(self):
        self.assertEqual(self.client.get('/api/v1/admin/settings').status_code, 401)
        for path in ('/logs', '/usage', '/memories', '/settings'):
            with self.subTest(path=path):
                self.get(path)
        for section in ('decision', 'permissions', 'behavior', 'execution', 'memory', 'vision', 'speech', 'appearance', 'recall', 'qq'):
            with self.subTest(section=section):
                self.get('/config/' + section)
        for kind in ('projects', 'packs', 'plugins', 'market', 'diagnostics'):
            with self.subTest(kind=kind):
                self.get('/resources/' + kind)
        self.assertEqual(self.request('GET', '/persona').status_code, 404)

    def test_market_action_job_reports_failure_and_success(self):
        import time
        from personai.plugins import marketplace
        def action(payload):
            response = self.request('POST', '/actions', json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            job = response.json()['data']
            deadline = time.monotonic() + 3
            while job['state'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
                job = self.get('/jobs/' + job['id'])
            return job
        self.assertEqual(action({'action': 'market.refresh'})['state'], 'completed')
        with patch.object(marketplace, 'install', side_effect=ValueError('安装包校验失败')):
            result = action({'action': 'market.install', 'id': 'text-utils', 'revision': self.get('/resources/market')['revision']})
        self.assertEqual(result['state'], 'failed')
        self.assertIn('安装包校验失败', result['error'])
        self.assertEqual(self.client.post('/api/v1/admin/actions', json={'action': 'market.refresh'}).status_code, 401)

    def test_retired_operations_are_unavailable_and_preserve_existing_data(self):
        from personai.config import get_personai_dir, atomic_write_json
        root = get_personai_dir()
        atomic_write_json(root / 'reset-request.json', {'confirmed': True})
        atomic_write_json(root / 'memory/keep.json', {'note': 'keep me'})
        for path, status in (('/overview', 404), ('/coding/old', 404),
                             ('/config/coding', 422), ('/resources/coding', 422),
                             ('/resources/data', 422)):
            self.assertEqual(self.request('GET', path).status_code, status, path)
        for action in ('data.reset', 'data.cancel_reset', 'coding.create', 'coding.launch',
                       'coding.cancel', 'coding.apply', 'coding.reset', 'coding.discard'):
            self.assertEqual(self.request('POST', '/actions', json={
                'action': action, 'confirmed': True, 'id': 'old', 'text': 'run',
            }).status_code, 422, action)
        self.assertTrue((root / 'memory/keep.json').is_file())

    def test_backup_remains_authenticated_and_contains_memory(self):
        import io
        import zipfile
        from personai.config import get_personai_dir, atomic_write_json
        atomic_write_json(get_personai_dir() / 'memory/keep.json', {'note': 'keep me'})
        self.assertEqual(self.client.get('/api/v1/admin/backup').status_code, 401)
        result = self.request('GET', '/backup')
        self.assertEqual(result.status_code, 200, result.text[:100] if result.status_code != 200 else '')
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertIn('memory/keep.json', archive.namelist())

    def test_local_model_api_config_preserves_model_without_automatic_controls(self):
        from personai.config import atomic_write_json, get_personai_dir, load_app_config
        from personai import decision
        atomic_write_json(get_personai_dir() / 'app-config.json', {
            'decision': {'enabled': True, 'preload': True, 'model': 'typed-decisions', 'device': 'cpu'},
            'unrelated': 'keep',
        })
        config = self.get('/config/decision')
        self.assertEqual(config['values'], {'decision.enabled': True})
        with patch.dict(os.environ, PERSONAI_DECISION_ENABLED='1'), patch.object(decision, 'decide') as invoke:
            result = self.request('PUT', '/config/decision', json={
                'revision': config['revision'], 'values': {'decision.enabled': False},
            })
        self.assertEqual(result.status_code, 200, result.text)
        invoke.assert_not_called()
        self.assertEqual(load_app_config()['decision']['model'], 'typed-decisions')
        self.assertEqual(load_app_config()['decision']['device'], 'cpu')
        self.assertEqual(load_app_config()['unrelated'], 'keep')

    def test_qq_configuration_and_restart_are_retained(self):
        from personai.services.qq_channel_service import get_qq_channel_service
        qq = self.get('/config/qq')
        credential = 'isolated-qq-fixture-token'
        values = {**qq['values'], 'enabled': True, 'bot_id': '123456', 'owner_id': '654321', 'token': credential}
        with patch.object(get_qq_channel_service(), 'restart') as restart:
            result = self.request('PUT', '/config/qq', json={'revision': qq['revision'], 'values': values})
        self.assertEqual(result.status_code, 200, result.text)
        restart.assert_called_once()
        saved = self.get('/config/qq')['values']
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['owner_id'], '654321')
        self.assertNotIn(credential, result.text)
        # An unchanged password is absent from the sanitized response/form.
        current = self.get('/config/qq')
        self.assertNotIn('token', current['values'])
        with patch.object(get_qq_channel_service(), 'restart'):
            result = self.request('PUT', '/config/qq', json={
                'revision': current['revision'], 'values': {**current['values'], 'owner_id': '765432'},
            })
        self.assertEqual(result.status_code, 200, result.text)
        from personai.qq_channel import load_qq_settings
        self.assertEqual(load_qq_settings().token, credential)

    def test_recall_edit_conflict_and_unrelated_settings_preserved(self):
        from personai.memory import embeddings as memory_embeddings
        from personai.config import load_app_config
        recall = self.get('/config/recall')
        values = dict(recall['values'], summaryEnabled=False)
        body = {'revision': recall['revision'], 'values': values}
        self.assertEqual(self.request('PUT', '/config/recall', json=body).status_code, 200)
        self.assertFalse(memory_embeddings.load_settings()['summaryEnabled'])
        self.assertEqual(self.request('PUT', '/config/recall', json=body).status_code, 409)
        behavior = self.get('/config/behavior')
        appearance = self.get('/config/appearance')
        appearance['values']['uiTheme.mode'] = 'Dark'
        self.assertEqual(self.request('PUT', '/config/appearance', json={
            'revision': appearance['revision'], 'values': appearance['values'],
        }).status_code, 200)
        behavior['values']['notifications.enabled'] = False
        self.assertEqual(self.request('PUT', '/config/behavior', json={
            'revision': behavior['revision'], 'values': behavior['values'],
        }).status_code, 200)
        self.assertEqual(load_app_config()['uiTheme']['mode'], 'Dark')

    def test_grouped_settings_preserve_other_groups_and_reject_stale_edits(self):
        from personai.config import load_app_config
        memory = self.get('/config/memory')
        permissions = self.get('/config/permissions')
        permissions['values']['tools.webAccess.enabled'] = True
        self.assertEqual(self.request('PUT', '/config/permissions', json={
            'revision': permissions['revision'], 'values': permissions['values'],
        }).status_code, 200)
        memory['values']['autoMemoryEnabled'] = False
        payload = {'revision': memory['revision'], 'values': memory['values']}
        self.assertEqual(self.request('PUT', '/config/memory', json=payload).status_code, 200)
        self.assertFalse(load_app_config()['autoMemoryEnabled'])
        self.assertTrue(load_app_config()['tools']['webAccess']['enabled'])
        self.assertEqual(self.request('PUT', '/config/memory', json=payload).status_code, 409)
        self.assertNotIn('autoMemoryEnabled', self.get('/config/permissions')['values'])
        self.assertEqual(self.request('GET', '/config/capabilities').status_code, 422)

    def test_vision_tab_saves_chat_and_screen_models_in_their_original_stores(self):
        from personai.config import load_app_config
        from personai.settings_store import load_vision_settings
        settings = self.get('/settings')
        response = self.request('PUT', '/providers', json={
            'revision': settings['revision'], 'name': 'Visual test', 'model': 'vision',
            'baseUrl': 'http://127.0.0.1:11434/v1', 'credential': '',
        })
        provider_id = response.json()['data']['providers'][0]['id']
        vision = self.get('/config/vision')
        vision['values'].update(visionProviderId=provider_id, vision_provider_id=provider_id, interval_seconds=45)
        self.assertEqual(self.request('PUT', '/config/vision', json={
            'revision': vision['revision'], 'values': vision['values'],
        }).status_code, 200)
        self.assertEqual(load_app_config()['visionProviderId'], provider_id)
        self.assertEqual(load_vision_settings()['vision_provider_id'], provider_id)
        self.assertEqual(load_vision_settings()['interval_seconds'], 45)
        self.assertEqual(self.get('/config/vision')['values']['visionProviderId'], provider_id)

    def test_conversation_edit_invalidates_vectors_and_delete_is_remembered(self):
        memory_store.insert(session_id='s', turn_id='t', channel='desktop', scope='p',
                            created_at='2026-09-27', user_text='喜欢咖啡', assistant_text='收到')
        memory_store.save_vector('t', 'embedding-model', [1, 0])
        row = self.get('/memories?category=conversations')['items'][0]
        body = {key: row[key] for key in ('locator', 'revision', 'title', 'text')}
        body.update(category='conversations', title='喜欢茶', text='已经更正')
        self.assertEqual(self.request('PUT', '/memories', json=body).status_code, 200)
        self.assertFalse(memory_store.has_vectors('embedding-model', channel='desktop', scope='p'))
        self.assertEqual(memory_store.list_entries('咖啡'), [])
        self.assertEqual(len(memory_store.list_entries('喜欢茶')), 1)
        self.assertEqual(self.request('PUT', '/memories', json=body).status_code, 409)
        body['revision'] = self.get('/memories?category=conversations')['items'][0]['revision']
        self.assertEqual(self.request('DELETE', '/memories', json=body).status_code, 200)
        self.assertEqual(memory_store.count(), 0)
        self.assertFalse(memory_store.insert(session_id='s', turn_id='t', channel='desktop', scope='p',
                         created_at='2026-09-27', user_text='喜欢咖啡', assistant_text='收到'))

    def test_first_model_can_be_configured_without_native_wizard(self):
        from personai.first_run import first_run_needed
        settings = self.get('/settings')
        response = self.request('PUT', '/providers', json={
            'revision': settings['revision'], 'name': 'Local test', 'model': 'test',
            'baseUrl': 'http://127.0.0.1:11434/v1', 'credential': '',
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(first_run_needed(env={}))
        provider = response.json()['data']['providers'][0]
        self.assertNotIn('apiKey', provider)
        self.assertFalse(provider['hasCredential'])

    def test_memory_index_and_compaction_controls_validate_and_show_status(self):
        from personai.config import atomic_write_json, get_personai_dir, load_json_guarded
        path = get_personai_dir() / 'memory/recall-config.json'
        atomic_write_json(path, {'futureField': 'preserve'})
        current = self.get('/config/recall')
        self.assertEqual(current['memory']['episodes'], 0)
        self.assertIn(current['memory']['backend'], ('faiss-hnsw', 'exact'))
        values = {**current['values'], 'summaryMinTurns': 3, 'summaryMaxChars': 800,
                  'summaryInputChars': 8000, 'vectorBackend': 'exact', 'similarityThreshold': .7}
        result = self.request('PUT', '/config/recall', json={'revision': current['revision'], 'values': values})
        self.assertEqual(result.status_code, 200, result.text)
        saved = self.get('/config/recall')
        self.assertEqual(saved['values']['summaryMinTurns'], 3)
        self.assertEqual(saved['memory']['backend'], 'exact')
        self.assertEqual(load_json_guarded(path, {})['futureField'], 'preserve')
        for bad in ({'summaryMinTurns': 0}, {'summaryInputChars': 999999}, {'similarityThreshold': 2}, {'vectorBackend': 'remote'}):
            result = self.request('PUT', '/config/recall', json={'revision': saved['revision'], 'values': {**values, **bad}})
            self.assertEqual(result.status_code, 422, result.text)


if __name__ == '__main__':
    unittest.main()
