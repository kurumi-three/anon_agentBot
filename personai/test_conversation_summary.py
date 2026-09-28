"""Memory compaction/correction regressions with real SQLite and fake models."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from personai.memory import summary as summary, store as store, embeddings as emb, facts as memory


class SummaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, PERSONAI_DATA_DIR=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        recent = patch('personai.agent.sessions.list_conversation_messages', return_value=[])
        self.recent = recent.start()
        self.addCleanup(recent.stop)
        summary._cooldown.clear()
        self.model = Mock(return_value='用户决定采用方案乙；来源 t1。')

    def insert(self, count, start=0):
        for i in range(start, start+count):
            store.insert(session_id='s', turn_id=f't{i}', channel='desktop', scope='p',
                created_at=f'2026-09-26T12:{i:02d}:00Z', user_text=f'用户要求 {i}', assistant_text='助手未核实回复')

    def context(self, **kwargs):
        return summary.context('s', config=object(), complete=self.model, **kwargs)

    def test_threshold_and_incremental_summary(self):
        self.insert(5)
        self.assertEqual(self.context(), '')
        self.model.assert_not_called()
        self.insert(4, 5)
        self.assertIn('方案乙', self.context())
        self.assertEqual(store.summary_state('s')[0]['through_id'], 8)
        self.assertEqual(len(json.loads(self.model.call_args.args[0][1]['content'])['turns']), 8)
        self.context()
        self.assertEqual(self.model.call_count, 1)
        self.insert(5, 9)
        self.context()
        body = json.loads(self.model.call_args.args[0][1]['content'])
        self.assertIn('方案乙', body['previous_summary'])
        self.assertEqual(body['turns'][0]['turn_id'], 't8')
        self.assertEqual(store.summary_state('s')[0]['through_id'], 14)

    def test_recent_window_excluded(self):
        self.insert(9)
        self.recent.return_value = [{'turn_id': f't{i}'} for i in range(4, 9)]
        self.context()
        self.model.assert_not_called()
        self.recent.return_value = [{'turn_id': f't{i}'} for i in range(6, 9)]
        self.context()
        body = json.loads(self.model.call_args.args[0][1]['content'])
        self.assertEqual([r['turn_id'] for r in body['turns']], [f't{i}' for i in range(6)])

    def test_failure_backs_off_and_preserves_previous(self):
        self.insert(6)
        self.context()
        self.insert(6, 6)
        self.model.side_effect = RuntimeError('provider down')
        self.assertIn('方案乙', self.context())
        self.context()
        self.assertEqual(self.model.call_count, 2)

    def test_delete_during_request_does_not_resurrect_summary(self):
        self.insert(6)
        self.model.side_effect = lambda *a, **k: (store.forget('t0'), 'deleted fact')[1]
        self.assertEqual(self.context(), '')
        self.assertFalse(store.summary_state('s')[0])

    def test_disable_or_cancel_during_request(self):
        self.insert(6)
        self.model.side_effect = lambda *a, **k: (summary.set_enabled(False), 'hidden')[1]
        self.assertEqual(self.context(), '')
        self.assertFalse(store.summary_state('s')[0])
        self.model.reset_mock()
        self.context()
        self.model.assert_not_called()
        summary.set_enabled(True)
        self.context(should_stop=lambda: True)
        self.model.assert_not_called()

    def test_correct_invalidates_fts_vector_summary_and_rejects_old_writes(self):
        self.insert(6)
        self.context()
        store.save_vector('t0', 'model', [1., 0.], revision=1)
        self.assertTrue(store.correct('t0', '用户改喝美式', '收到', expected_user='用户要求 0', expected_assistant='助手未核实回复'))
        self.assertFalse(store.save_vector('t0', 'model', [1., 0.], revision=1))
        row = store.unembedded('model')[-1]
        self.assertEqual(row['revision'], 2)
        self.assertTrue(store.save_vector('t0', 'model', [0., 1.], revision=2))
        self.assertFalse(store.summary_state('s')[0])
        self.assertEqual(store.search('美式', channel='desktop', scope='p')[0]['turn_id'], 't0')
        self.assertFalse(store.correct('t0', '覆盖', '旧值', expected_user='用户要求 0', expected_assistant='助手未核实回复'))

    def test_old_database_can_index_before_first_new_turn(self):
        path = store.db_path()
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(store._SCHEMA)
            conn.execute("INSERT INTO episodes(session_id,turn_id,channel,scope,created_at,user_text,assistant_text) VALUES('s','t','desktop','p','now','test','ok')")
            conn.commit()
        row = store.unembedded('m')[0]
        self.assertEqual(row['revision'], 1)
        self.assertTrue(store.save_vector('t', 'm', [1., 0.], revision=row['revision']))

    def test_probe_uses_only_fixed_samples(self):
        with patch.object(emb, 'configured', return_value=object()), patch.object(emb, 'embed', return_value=[[1,0], [.9,.1], [0,1]]) as embed:
            result = emb.probe()
        self.assertTrue(result['signal'])
        self.assertEqual(result['dimensions'], 2)
        self.assertEqual(embed.call_args.args[0], ['我对花生过敏', '吃花生会让我过敏', '今天修好了电脑风扇'])

    def test_preference_explicit_correction_wins_but_inference_cannot_replace_it(self):
        # Exercise the overwrite policy separately from episode corrections.
        old = {'source': 'user_stated', 'confidence': .9}
        self.assertTrue(memory._should_overwrite(old, {'source': 'user_stated', 'confidence': .9}))
        self.assertFalse(memory._should_overwrite(old, {'source': 'extracted', 'confidence': 1.0}))

    def test_character_budget_triggers_before_turn_threshold_and_preserves_tail_correction(self):
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', summaryInputChars=2000)
        store.insert(session_id='s', turn_id='long', channel='desktop', scope='p', created_at='now',
            user_text='项目背景' + '资料' * 2000 + '更正：最终预算是三千元', assistant_text='尚待确认')
        self.context()
        body = json.loads(self.model.call_args.args[0][1]['content'])
        self.assertIn('最终预算是三千元', body['turns'][0]['user'])
        self.assertIn('省略', body['turns'][0]['user'])
        self.assertLessEqual(sum(len(t['user']) + len(t['assistant_unverified']) for t in body['turns']), 2000)

    def test_budget_only_advances_over_included_whole_turns(self):
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', summaryInputChars=2000)
        for i in range(6):
            store.insert(session_id='s', turn_id=f'b{i}', channel='desktop', scope='p', created_at='now',
                user_text='原文' * 300, assistant_text='回答' * 200)
        self.context()
        body = json.loads(self.model.call_args.args[0][1]['content'])
        self.assertEqual(len(body['turns']), 2)
        self.assertEqual(store.summary_state('s')[0]['through_id'], 2)

    def test_separate_summary_provider_and_output_limit(self):
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='',
            summaryProviderId='summary-model', summaryMaxChars=500, summaryMinTurns=2)
        self.insert(2)
        from personai.config import atomic_write_json
        atomic_write_json(self.root / 'model-providers.json', [{'id': 'summary-model', 'enabled': True}])
        selected = object()
        self.model.return_value = '摘' * 1000
        with patch('personai.provider_client.resolve_model_config_by_id', return_value=selected) as resolver:
            self.context()
        resolver.assert_called_once_with('summary-model')
        self.assertIs(self.model.call_args.kwargs['config'], selected)
        self.assertLessEqual(len(store.summary_state('s')[0]['content']), 500)

    def test_setting_change_during_request_rejects_late_summary(self):
        self.insert(6)
        self.model.side_effect = lambda *a, **k: (
            emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', summaryProviderId='other'),
            'old model content')[1]
        self.assertEqual(self.context(), '')
        self.assertFalse(store.summary_state('s')[0])

    def test_enlarged_short_term_window_does_not_duplicate_cached_summary(self):
        self.insert(8)
        self.context()
        self.recent.return_value = [{'turn_id': f't{i}'} for i in range(3,8)]
        self.assertEqual(self.context(), '')

    def test_config_writes_preserve_unknown_fields_and_summary_preferences(self):
        from personai.config import atomic_write_json
        path = self.root / 'memory/recall-config.json'
        atomic_write_json(path, {'futureField': {'keep': True}, 'summaryMinTurns': 3})
        summary.set_enabled(False)
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='')
        saved = json.loads(path.read_text('utf-8'))
        self.assertEqual(saved['futureField'], {'keep': True})
        self.assertEqual(saved['summaryMinTurns'], 3)
        self.assertFalse(saved['summaryEnabled'])


    def test_disabled_summary_provider_never_falls_back_to_another_model(self):
        from personai.config import atomic_write_json
        emb.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', summaryProviderId='disabled')
        atomic_write_json(self.root / 'model-providers.json', [{'id': 'disabled', 'enabled': False}])
        self.insert(6)
        self.assertEqual(self.context(), '')
        self.model.assert_not_called()
