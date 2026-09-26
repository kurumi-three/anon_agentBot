"""Accounting boundary regressions using real SQLite and fake HTTP, never real models."""
from contextlib import closing
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch

import httpx

from personai import provider_client, usage, usage_store
from personai.provider_client import ModelConfig
from personai.test_usage import _FakeResponse, _FakeStream, _IsolatedDataDir

CFG = ModelConfig('http://usage-boundary/v1', 'fake-key', 'model-a', 0.3,
                  provider_id='p1', provider_name='Test')


class AccountingBoundariesTest(_IsolatedDataDir):
    def test_vision_estimate_excludes_image_bytes_and_records_once(self):
        from sidecar.vision_watcher.summarize import generate_summary
        response = httpx.Response(200, json={'choices': [{'message': {'content': 'editing code'}}]},
                                  request=httpx.Request('POST', 'http://vision/v1/chat/completions'))
        provider = {'id': 'p1', 'name': 'Test', 'baseUrl': 'http://vision/v1',
                    'apiKey': 'fake-key', 'model': 'model-a'}
        with patch('sidecar.vision_watcher.summarize.httpx.post', return_value=response):
            for image in ('abc', 'a' * 1_000_000):
                self.assertEqual(generate_summary(image, provider), 'editing code')
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute('SELECT source, prompt_tokens, estimated FROM llm_usage').fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], rows[1])
        self.assertEqual((rows[0][0], rows[0][2]), ('vision', 1))
        self.assertLess(rows[0][1], 200)

    def test_tool_schema_is_included_in_missing_usage_estimate(self):
        response = _FakeResponse({'choices': [{'message': {'content': 'ok'}}]})
        schema = [{'type': 'function', 'function': {'name': 'test', 'description': 'd' * 1000,
                                                   'parameters': {'type': 'object'}}}]
        with patch('personai.provider_client.httpx.post', return_value=response):
            provider_client.complete_chat([{'role': 'user', 'content': 'hi'}], config=CFG)
            provider_client.complete_chat([{'role': 'user', 'content': 'hi'}], config=CFG, tools=schema)
        with closing(sqlite3.connect(self.db)) as conn:
            counts = [r[0] for r in conn.execute('SELECT prompt_tokens FROM llm_usage ORDER BY id')]
        self.assertEqual(len(counts), 2)
        self.assertGreater(counts[1] - counts[0], 250)

    def test_usage_at_eof_without_newline_is_not_lost(self):
        chunks = ['data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                  'data: {"choices":[],"usage":{"prompt_tokens":17,"completion_tokens":3}}']
        with patch('personai.provider_client.httpx.stream', return_value=_FakeStream(chunks)):
            self.assertEqual(provider_client.stream_chat([{'role': 'user', 'content': 'hi'}], config=CFG), 'ok')
        totals = usage.usage_overview(7)['totals']
        self.assertEqual((totals['calls'], totals['promptTokens'], totals['estimatedCalls']), (1, 17, 0))

    def test_accepted_stream_failure_is_accounted_without_replay(self):
        for with_content in (False, True):
            class BrokenStream(_FakeStream):
                def iter_text(self):
                    if with_content:
                        yield 'data: {"choices":[{"delta":{"content":"partial"}}]}\n'
                    raise httpx.ConnectError('after response accepted')
            with self.subTest(with_content=with_content), patch(
                'personai.provider_client.httpx.stream', return_value=BrokenStream([])) as stream:
                with self.assertRaises(httpx.ConnectError):
                    provider_client.stream_chat([{'role': 'user', 'content': 'hi'}], config=CFG)
                self.assertEqual(stream.call_count, 1)
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute('SELECT status, estimated FROM llm_usage').fetchall()
        self.assertEqual(rows, [('error', 1), ('error', 1)])

    def test_unaccepted_request_is_not_recorded_as_consumption(self):
        with patch('personai.provider_client.httpx.stream', side_effect=httpx.ConnectError('not connected')):
            with self.assertRaises(httpx.ConnectError):
                provider_client.stream_chat([{'role': 'user', 'content': 'hi'}], config=CFG, retries=0)
        self.assertFalse(self.db.exists())

    def test_invalid_success_response_keeps_usage_with_error_status(self):
        response = _FakeResponse({'choices': [{'message': {'content': ''}}],
                                  'usage': {'prompt_tokens': 20, 'completion_tokens': 5}})
        with patch('personai.provider_client.httpx.post', return_value=response):
            with self.assertRaises(RuntimeError):
                provider_client.complete_chat([{'role': 'user', 'content': 'hi'}], config=CFG)
        self.assertEqual(self.read_scalar('SELECT status, prompt_tokens, estimated FROM llm_usage'),
                         ('error', 20, 0))
        self.assertEqual(usage.usage_overview(7)['totals']['calls'], 1)

    def test_stopping_partial_stream_records_one_cancelled_estimate(self):
        stop = threading.Event()
        response = _FakeStream(['data: {"choices":[{"delta":{"content":"partial"}}]}\n',
                                'data: {"choices":[{"delta":{"content":"late"}}]}\n'])
        with patch('personai.provider_client.httpx.stream', return_value=response):
            result = provider_client.stream_chat([{'role': 'user', 'content': 'hi'}], config=CFG,
                                                  on_delta=lambda _: stop.set(), should_stop=stop.is_set)
        self.assertEqual(result, 'partial')
        self.assertEqual(self.read_scalar('SELECT status, estimated FROM llm_usage'), ('cancelled', 1))
        self.assertEqual(usage.usage_overview(7)['totals']['calls'], 1)

    def test_changed_model_does_not_reprice_previous_model(self):
        self.write_providers([{'id': 'p1', 'model': 'model-b', 'pricing': {'input': 2, 'output': 8}}])
        self.seed(provider_id='p1', model='model-a')
        self.seed(provider_id='p1', model='model-b')
        report = usage.usage_overview(7)
        models = {row['model']: row for row in report['byModel']}
        self.assertIsNone(models['model-a']['cost'])
        self.assertFalse(models['model-a']['priced'])
        self.assertGreater(models['model-b']['cost'], 0)
        self.assertEqual(report['totals']['unpricedCalls'], 1)

    def test_nonfinite_pricing_cannot_break_report_json(self):
        self.write_providers([{'id': 'p1', 'model': 'model-a',
                               'pricing': {'input': 'Infinity', 'output': 'NaN'}}])
        self.seed(provider_id='p1', model='model-a')
        result = usage.usage_overview(7)
        json.dumps(result, allow_nan=False)
        self.assertIsNone(result['totals']['cost'])
        self.assertEqual(result['totals']['unpricedCalls'], 1)

    def test_database_write_failure_does_not_change_reply(self):
        response = _FakeResponse({'choices': [{'message': {'content': 'still works'}}],
                                  'usage': {'prompt_tokens': 10, 'completion_tokens': 2}})
        with patch('personai.provider_client.httpx.post', return_value=response), patch(
            'personai.usage_store.db_path', side_effect=OSError('read-only directory')):
            with self.assertLogs('personai.usage', level='WARNING'):
                self.assertEqual(provider_client.complete_chat([{'role': 'user', 'content': 'hi'}], config=CFG), 'still works')

    def test_read_does_not_create_schema_and_storage_failure_is_not_zero(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute('CREATE TABLE unrelated (id INTEGER)')
            conn.commit()
        self.assertEqual(usage.usage_overview(7)['totals']['calls'], 0)
        self.assertIsNone(self.read_scalar("SELECT name FROM sqlite_master WHERE name='llm_usage'"))
        with patch('personai.usage_store.sqlite3.connect', side_effect=sqlite3.OperationalError('database is locked')):
            with self.assertRaises(sqlite3.OperationalError):
                usage.usage_overview(7)

    def test_recreated_database_and_daily_retention_are_supported(self):
        self.seed()
        self.write_sql('DROP TABLE llm_usage')
        self.seed()
        self.assertEqual(usage.usage_overview(7)['totals']['calls'], 1)
        self.write_sql("UPDATE llm_usage SET created_at='2000-01-01T00:00:00.000Z'")
        last = usage_store._last_pruned[str(usage_store.db_path())]
        with patch('personai.usage_store.time.monotonic', return_value=last + 86401):
            self.seed()
        self.assertEqual(self.read_scalar('SELECT COUNT(*) FROM llm_usage')[0], 1)

    def test_report_uses_one_snapshot_while_another_call_is_recorded(self):
        self.seed()
        with usage_store.read_records('2000-01-01') as (first, records):
            self.seed()
            self.assertIsNotNone(first)
            self.assertEqual(len(list(records)), 1)
        self.assertEqual(usage.usage_overview(7)['totals']['calls'], 2)

    def test_runtime_worker_tags_desktop_qq_and_task_sessions(self):
        from personai.agent_host import AgentHost
        from personai.agent_runtime import RuntimeAdapterRegistry, RuntimeEvents
        from personai.assistant_identity import ASSISTANT_TARGET_ID
        from personai.conversation import ConversationService
        from personai.runtimes.chat_api import ChatApiRuntimeAdapter
        registry = RuntimeAdapterRegistry()
        registry.register(ChatApiRuntimeAdapter(resolve_default=lambda _: CFG, tools_enabled=False))
        host = AgentHost(runtime_registry=registry)
        self.addCleanup(host.clear_runtime_bindings)
        service = ConversationService(host=host)
        expected = []
        response = _FakeStream(['data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                                'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n',
                                'data: [DONE]\n'])
        with patch('personai.provider_client.httpx.stream', return_value=response), patch(
            'personai.prompt_builder.build_system_prompt', return_value='pet'), patch(
            'personai.assistant_identity.build_task_prompt', return_value='pet task'):
            for source in ('desktop', 'qq', 'task'):
                done = threading.Event()
                events = RuntimeEvents(on_finished=lambda _: done.set())
                if source == 'task':
                    run = host.start_agent(ASSISTANT_TARGET_ID, content='hello', events=events)
                else:
                    run = service.start('hello', channel=source, events=events)
                self.assertTrue(done.wait(5), source)
                expected.append((source, run['sessionId']))
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute('SELECT source, session_id FROM llm_usage ORDER BY id').fetchall()
        self.assertEqual(rows, expected)


if __name__ == '__main__':
    unittest.main()
