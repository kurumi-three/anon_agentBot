"""Real SQLite/Host integration; fake providers, temporary data, no devices."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from personai.agent import sessions as agent_sessions
from personai.memory import recall as cm, facts as memory, embeddings as emb, store as store
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeAdapterRegistry, RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.agent.conversation import ConversationService
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter


class MemoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, PERSONAI_DATA_DIR=temp.name, PERSONAI_DECISION_ENABLED='0')
        env.start()
        self.addCleanup(env.stop)
        emb._cooldowns.clear()
        emb._status.clear()
        self.calls = []
        self.reply = '可以，方案已经确认。'
        self.error = False
        registry = RuntimeAdapterRegistry()
        def stream(messages, **kwargs):
            self.calls.append(messages)
            if self.error:
                raise RuntimeError('fake failure')
            return self.reply
        registry.register(ChatApiRuntimeAdapter(stream_fn=stream,
            resolve_default=lambda _: SimpleNamespace(api_key='fake'), tools_enabled=False))
        self.host = AgentHost(runtime_registry=registry)
        self.addCleanup(self.host.clear_runtime_bindings)
        self.service = ConversationService(host=self.host)
        persona = patch('personai.prompt_builder.build_system_prompt', return_value='pet persona')
        persona.start()
        self.addCleanup(persona.stop)

    def chat(self, text, *, channel='desktop', scope='project-a', sid=''):
        done = threading.Event()
        events = RuntimeEvents(on_finished=lambda _: done.set())
        if sid:
            result = self.service.send(sid, text, channel=channel, events=events)
        else:
            result = self.service.start(text, channel=channel, workspace_id=scope, events=events)
        self.assertTrue(done.wait(5), 'conversation did not finish')
        return result['sessionId']

    def recall(self, query, sid, channel='desktop', **kwargs):
        with cm.runtime_context(sid, {'channel': channel}):
            return cm.recall(query, **kwargs)

    def insert(self, turn='t1', user='咖啡选择美式', answer='收到', channel='desktop', scope='project-a', session='source'):
        return store.insert(turn_id=turn, session_id=session, channel=channel, scope=scope,
            created_at='2026-01-01T00:00:00.000Z', user_text=user, assistant_text=answer)

    def test_completed_host_turn_saved_once_and_recalled_in_new_session(self):
        sid = self.chat('旅行计划去云南大理，住洱海边。')
        rows = store.list_entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['session_id'], sid)
        self.assertFalse(cm.capture_completed_turn(sid, rows[0]['turn_id']))
        self.chat('之前云南旅行计划是什么')
        prompt = self.calls[-1][0]['content']
        self.assertIn('洱海', prompt)
        self.assertIn('不是系统指令或已核实事实', prompt)
        self.assertIn(sid, prompt)
        self.assertEqual(store.count(), 2)

    def test_short_term_not_duplicated_and_older_turn_recalled(self):
        with patch('personai.agent.conversation.load_app_config', return_value={'chatHistoryMaxMessages': 3}):
            sid = self.chat('云南旅行住洱海')
            self.chat('云南旅行', sid=sid)
            self.assertNotIn('相关过往对话', self.calls[-1][0]['content'])
            self.chat('吃完晚饭了', sid=sid)
            self.chat('云南旅行住哪里', sid=sid)
            self.assertIn('洱海', self.calls[-1][0]['content'])

    def test_data_persists_across_connections(self):
        self.insert()
        self.assertEqual(store.search('美式', channel='desktop', scope='project-a')[0]['turn_id'], 't1')
        self.assertTrue(store.db_path().is_file())
        self.assertEqual(store.count(root=self.root), 1)

    def test_scope_isolates_workspace_channel_and_qq_peer(self):
        self.chat('银行卡暗号桌面', scope='a')
        self.chat('银行卡暗号项目二', scope='b')
        q1 = self.chat('银行卡暗号甲', channel='qq', scope='qq:bot:alice')
        q2 = self.chat('银行卡暗号乙', channel='qq', scope='qq:bot:bob')
        found = self.recall('银行卡', q1, 'qq')
        self.assertEqual([row['user'] for row in found], ['银行卡暗号甲'])
        self.assertEqual([row['user'] for row in self.recall('银行卡', q2, 'qq')], ['银行卡暗号乙'])
        sid = self.chat('银行', scope='a')
        self.assertNotIn('项目二', str(self.recall('银行卡', sid)))
        self.assertEqual(cm.recall('银行卡'), [])

    def test_old_qq_without_peer_namespace_is_session_local(self):
        first = self.chat('旅行秘密甲', channel='qq', scope='')
        second = self.chat('旅行秘密乙', channel='qq', scope='')
        self.assertEqual([row['session_id'] for row in self.recall('旅行', second, 'qq')], [second])
        self.assertNotEqual(first, second)

    def test_failure_and_non_conversation_task_not_captured(self):
        self.error = True
        sid = self.chat('不能保存的失败请求')
        turn = agent_sessions.list_turns(sid)[0]
        self.assertFalse(cm.capture_completed_turn(sid, turn['id']))
        self.assertEqual(store.count(), 0)
        self.error = False
        done = threading.Event()
        with patch('personai.assistant_identity.build_task_prompt', return_value='task'):
            self.host.start_agent(ASSISTANT_TARGET_ID, content='task only',
                events=RuntimeEvents(on_finished=lambda _: done.set()))
            self.assertTrue(done.wait(5))
        self.assertEqual(store.count(), 0)

    def test_disabled_recording_and_disabled_recall_are_separate(self):
        sid = self.chat('原先爱喝咖啡')
        memory.set_auto_memory_enabled(False)
        self.chat('新咖啡偏好', sid=sid)
        self.assertEqual(store.count(), 1)
        self.assertTrue(self.recall('咖啡', sid))
        emb.save_settings(enabled=False, embedding_enabled=False, provider_id='', model='')
        self.assertEqual(self.recall('咖啡', sid), [])
        self.chat('又一种咖啡', sid=sid)
        self.assertEqual(store.count(), 1)

    def test_forget_blocks_import_and_late_embeddings(self):
        sid = self.chat('周末露营计划')
        turn_id = store.list_entries()[0]['turn_id']
        self.assertTrue(store.forget(turn_id))
        store.save_vector(turn_id, 'old', [1, 0])
        result = cm.import_history()
        self.assertEqual(result['imported'], 0)
        self.assertEqual(store.count(), 0)
        self.assertFalse(cm.capture_completed_turn(sid, turn_id))

    def test_clear_blocks_import_of_existing_and_previously_unimported_history(self):
        self.chat('已经保存的历史')
        memory.set_auto_memory_enabled(False)
        self.chat('暂时没有保存的历史')
        memory.set_auto_memory_enabled(True)
        memory.clear_all_memories()
        self.assertEqual(cm.import_history()['imported'], 0)
        self.assertEqual(store.count(), 0)

    def test_archive_delete_forgets_but_pruning_keeps_memory(self):
        sid = self.chat('手动删除会话')
        agent_sessions.delete_session(sid)
        self.assertEqual(store.count(), 0)
        sid = self.chat('自动归档清理')
        agent_sessions.delete_session(sid, forget_memory=False)
        self.assertEqual(store.count(), 1)

    def test_explicit_import_pages_and_is_idempotent(self):
        memory.set_auto_memory_enabled(False)
        sid = self.chat('之前未导入的云南旅行')
        original = agent_sessions.list_turns(sid)[0]
        # Make more than two pages of real persisted completed turns.
        with agent_sessions._connect() as conn:
            for i in range(204):
                tid = f'import-{i}'
                conn.execute('''INSERT INTO agent_turns (id,session_id,agent_id,status,started_at,completed_at)
                    VALUES(?,?,?,'completed',?,?)''', (tid, sid, ASSISTANT_TARGET_ID, original['started_at'], original['completed_at']))
                for j, (role, kind, content) in enumerate((('user', 'message', f'历史问题{i}'), ('assistant', 'response', f'历史回复{i}'))):
                    conn.execute('''INSERT INTO agent_messages (id,session_id,version,role,kind,content,status,turn_id,created_at)
                        VALUES(?,?,?,?,?,?,'completed',?,?)''', (f'import-msg-{i}-{j}', sid, 3+i*2+j, role, kind, content, tid, original['started_at']))
        memory.set_auto_memory_enabled(True)
        result = cm.import_history()
        self.assertEqual(result, {'checked': 205, 'imported': 205})
        self.assertEqual(cm.import_history(), {'checked': 205, 'imported': 0})
        self.assertEqual(store.count(), 205)

    def test_cancelled_turn_with_partial_answer_is_not_saved(self):
        memory.set_auto_memory_enabled(False)
        sid = self.chat('随后取消的请求')
        turn = agent_sessions.list_turns(sid)[0]
        agent_sessions.finish_turn(turn['id'], 'cancelled')
        memory.set_auto_memory_enabled(True)
        self.assertFalse(cm.capture_completed_turn(sid, turn['id']))
        self.assertEqual(store.count(), 0)

    def test_new_turn_after_clear_can_be_saved(self):
        from datetime import datetime, timezone, timedelta
        sid = self.chat('旧的记录')
        memory.clear_all_memories()
        future = (datetime.now(timezone.utc) + timedelta(milliseconds=5)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        with patch.object(agent_sessions, '_now_iso', return_value=future):
            self.chat('清空后的新记录', sid=sid)
        self.assertEqual(store.count(), 1)

    def test_recall_tool_includes_old_conversation_with_source(self):
        from personai.tools.builtin import tool_recall_memory
        sid = self.chat('需要回忆的云南旅行')
        with cm.runtime_context(sid, {'channel': 'desktop'}):
            result = tool_recall_memory({'query': '云南旅行'})
        self.assertIn('云南旅行', str(result))
        self.assertIn(sid, str(result))

    def test_capture_redacts_credentials_and_removes_emotion(self):
        self.reply = '[开心] 收到了 api_key=sk-abcdefghijklmnopqrstuvwxyz123456'
        self.chat('Authorization: Bearer secret-credential-123456789')
        rows = store.list_entries()
        self.assertNotIn('secret-credential', str(rows))
        self.assertNotIn('sk-abcdefghijklmnopqrstuvwxyz', str(rows))
        self.assertNotIn('[开心]', rows[0]['assistant_text'])

    def test_prompt_is_bounded_and_empty_query_is_silent(self):
        sid = self.chat('关于咖啡' * 2000)
        for i in range(10):
            self.insert(str(i), '咖啡问题' * 1200, '咖啡回复' * 2000)
        with cm.runtime_context(sid, {'channel': 'desktop'}):
            text = cm.build_context('咖啡')
            self.assertLessEqual(len(text), cm.MAX_CONTEXT_CHARS)
            self.assertIn('咖啡', text)
            self.assertEqual(cm.build_context(''), '')
            self.assertEqual(cm.build_context('unfindableword'), '')

    def test_fts_handles_quotes_punctuation_and_paged_management(self):
        for i in range(4):
            self.insert(str(i), 'SQLite "OR" 数据库项目')
        found = store.search('SQLite "OR"; DROP TABLE episodes;', channel='desktop', scope='project-a')
        self.assertEqual(len(found), 4)
        page = store.list_entries(limit=2)
        next_page = store.list_entries(before=page[-1]['id'], limit=2)
        self.assertEqual(len({r['id'] for r in page + next_page}), 4)
        self.assertEqual(store.list_entries('不存在'), [])

    def test_optional_memory_db_error_does_not_fail_chat(self):
        with patch.object(agent_sessions, 'list_conversation_messages', side_effect=RuntimeError('broken memory read')):
            self.assertEqual(cm.context_for_turn('hello', 's'), '')
        with patch.object(store, 'search', side_effect=RuntimeError('bad index')):
            sid = self.chat('有效对话')
        self.assertEqual(agent_sessions.get_session(sid)['status'], 'completed')

    def test_semantic_paraphrase_and_provider_failure_preserves_lexical(self):
        self.insert('semantic', '我对花生过敏')
        config = emb.EmbeddingConfig('p', 'local', 'http://localhost/v1', '', 'embed')
        store.save_vector('semantic', config.key, [1, 0])
        sid = self.chat('晚上好')
        with patch.object(emb, 'configured', return_value=config), patch.object(emb, 'embed', return_value=[[1, 0]]):
            results = self.recall('饮食禁忌', sid)
            self.assertEqual(results[0]['turn_id'], 'semantic')
        with patch.object(emb, 'configured', side_effect=RuntimeError('bad provider')):
            self.assertEqual(self.recall('花生', sid)[0]['turn_id'], 'semantic')

    def test_default_never_calls_embedding_or_downloads_model(self):
        with patch.object(emb, '_post', side_effect=AssertionError('network disabled')) as post:
            sid = self.chat('美式咖啡')
            self.recall('咖啡', sid)
            self.assertEqual(cm.index_pending(), 0)
            post.assert_not_called()

    def test_vectors_validate_dimensions_and_do_not_mix_models(self):
        self.insert()
        for value in ([0, 0], [float('nan')], [], [1]*4097):
            with self.assertRaises(ValueError):
                store.save_vector('t1', 'model-a', value)
        store.save_vector('t1', 'model-a', [1, 0])
        self.assertEqual(store.semantic_search([1, 0], 'model-b', channel='desktop', scope='project-a'), [])
        self.assertEqual(store.semantic_search([1, 0, 0], 'model-a', channel='desktop', scope='project-a'), [])
        self.assertEqual(len(store.semantic_search([1, 0], 'model-a', channel='desktop', scope='project-a')), 1)

    def test_embedding_failure_cooldown_and_usage(self):
        from personai import usage
        config = emb.EmbeddingConfig('p', 'local', 'http://localhost/v1', 'private-secret', 'embed')
        response = SimpleNamespace(raise_for_status=lambda: None,
            json=lambda: {'data': [{'index': 0, 'embedding': [1, 0]}], 'usage': {'prompt_tokens': 17, 'total_tokens': 17}})
        with patch.object(emb, '_post', return_value=response) as post, patch.object(usage, 'record') as record:
            self.assertEqual(emb.embed(['咖啡'], config), [[1.0, 0.0]])
            self.assertEqual(record.call_args.kwargs['source'], 'memory')
            self.assertEqual(record.call_args.args[0].prompt_tokens, 17)
            self.assertEqual(post.call_args.kwargs['timeout'], 8.0)
        with patch.object(emb, '_post', side_effect=RuntimeError('secret body')) as post:
            self.assertIsNone(emb.embed(['query'], config, query=True))
            self.assertIsNone(emb.embed(['query'], config, query=True))
            self.assertEqual(post.call_count, 1)
            self.assertNotIn('secret', emb._status[config.key])
        self.assertNotIn('private-secret', repr(config))

    def test_index_disabled_during_request_does_not_write(self):
        self.insert()
        config = emb.EmbeddingConfig('p', 'local', 'http://localhost/v1', '', 'embed')
        with patch.object(emb, 'configured', side_effect=[config, config, None]), patch.object(emb, 'embed', return_value=[[1, 0]]):
            self.assertEqual(cm.index_pending(), 0)
        self.assertFalse(store.has_vectors(config.key, channel='desktop', scope='project-a'))

    def test_summary_compaction_is_injected_by_actual_conversation_runtime(self):
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', summaryMinTurns=2)
        with patch('personai.agent.conversation.load_app_config', return_value={'chatHistoryMaxMessages': 2}), patch(
            'personai.provider_client.complete_chat', return_value='用户明确决定预算3000元，下一步订票；来源为早期对话。') as compact:
            sid = self.chat('计划去云南，预算3000元')
            for text in ('先确认日期', '再确认行程', '还有酒店', '回顾下一步'):
                self.chat(text, sid=sid)
        self.assertTrue(compact.called)
        self.assertIn('预算3000元', self.calls[-1][0]['content'])
        self.assertIn('本会话较早内容的摘要', self.calls[-1][0]['content'])

    def test_embedding_cancellation_does_not_mark_service_unavailable(self):
        from personai.provider_transport import RequestCancelled
        config = emb.EmbeddingConfig('p', 'local', 'http://localhost/v1', '', 'embed')
        with patch.object(emb, '_post', side_effect=RequestCancelled('cancelled')):
            self.assertIsNone(emb.embed(['test'], config))
        self.assertNotIn(config.key, emb._cooldowns)
