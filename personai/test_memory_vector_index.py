"""Real FAISS and SQLite retrieval, mutation and isolation regressions."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch

from personai.memory import store, embeddings, vector_index


class VectorIndexTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PERSONAI_DATA_DIR=str(self.root)))
        vector_index.clear_cache()
        self.addCleanup(vector_index.clear_cache)

    def insert(self, turn, vector, *, scope='project', channel='desktop', model='model'):
        store.insert(session_id='source', turn_id=turn, channel=channel, scope=scope,
                     created_at='2026-09-28', user_text='memory ' + turn, assistant_text='reply')
        store.save_vector(turn, model, vector)

    def search(self, vector, **kw):
        return store.semantic_search(vector, 'model', channel='desktop', scope='project', **kw)

    def test_retrieves_older_than_2000_with_faiss_and_exact_fallback(self):
        self.insert('old-relevant', [1, 0, 0, 0])
        # Seed many durable rows in one transaction; none is close to the query.
        blob = struct.pack('<4f', 0, 1, 0, 0)
        with store.connection(write=True) as conn:
            conn.executemany('''INSERT INTO episodes(turn_id,session_id,channel,scope,created_at,
                user_text,assistant_text,vector_key,vector,dimensions) VALUES(?, 's', 'desktop',
                'project','2026-09-28','irrelevant','reply','model',?,4)''',
                [(f'new-{i}', blob) for i in range(2100)])
        self.assertEqual(self.search([1,0,0,0])[0]['turn_id'], 'old-relevant')
        with patch.object(vector_index, '_libraries', return_value=None):
            self.assertEqual(self.search([1,0,0,0])[0]['turn_id'], 'old-relevant')
        if vector_index.available():
            self.assertEqual(vector_index.cache_status()['vectors'], 2101)

    def test_scope_model_dimension_and_short_term_exclusion(self):
        self.insert('right', [1,0])
        self.insert('other-project', [1,0], scope='other')
        self.insert('qq-peer', [1,0], scope='qq:bot:peer', channel='qq')
        self.insert('other-model', [1,0], model='other')
        self.insert('other-dimensions', [1,0,0])
        self.assertEqual([r['turn_id'] for r in self.search([1,0])], ['right'])
        self.assertEqual(self.search([1,0], exclude_turns=['right']), [])

    def test_append_backfill_replacement_delete_and_reindex_are_fresh(self):
        self.insert('older', [0,1])
        self.insert('first', [1,0])
        self.assertEqual(self.search([1,0])[0]['turn_id'], 'first')
        self.insert('second', [1,0])
        self.assertEqual({r['turn_id'] for r in self.search([1,0])}, {'first','second'})
        store.save_vector('older', 'model', [1,0])
        self.assertEqual(len(self.search([1,0])), 3)
        store.forget('first')
        self.assertNotIn('first', [r['turn_id'] for r in self.search([1,0])])
        store.correct('older', 'corrected', 'new reply', expected_user='memory older', expected_assistant='reply')
        self.assertNotIn('older', [r['turn_id'] for r in self.search([1,0])])
        self.assertFalse(store.save_vector('older', 'model', [1,0], revision=1))
        self.assertTrue(store.save_vector('older', 'model', [1,0], revision=2))
        self.assertIn('older', [r['turn_id'] for r in self.search([1,0])])
        store.clear()
        self.assertEqual(self.search([1,0]), [])

    def test_out_of_order_initial_embedding_is_added(self):
        store.insert(session_id='s', turn_id='early', channel='desktop', scope='project',
            created_at='now', user_text='early', assistant_text='reply')
        self.insert('late', [0,1])
        self.assertEqual(self.search([1,0]), [])
        store.save_vector('early', 'model', [1,0])
        self.assertEqual(self.search([1,0])[0]['turn_id'], 'early')

    def test_backend_failure_memory_limit_and_explicit_exact_keep_results(self):
        self.insert('saved', [1,0])
        with patch.object(vector_index, '_get_index', side_effect=RuntimeError('broken optional index')):
            self.assertEqual(self.search([1,0])[0]['turn_id'], 'saved')
        with patch.object(vector_index, 'MAX_CACHE_BYTES', 1):
            self.assertEqual(self.search([1,0])[0]['turn_id'], 'saved')
        embeddings.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', vectorBackend='exact')
        with patch.object(vector_index, '_libraries', side_effect=AssertionError('exact must not import FAISS')):
            self.assertEqual(self.search([1,0])[0]['turn_id'], 'saved')

    def test_concurrent_queries_and_separate_data_directories(self):
        self.insert('current', [1,0])
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store.insert(session_id='s', turn_id='different', channel='desktop', scope='project',
            created_at='now', user_text='different', assistant_text='reply', root=other)
        store.save_vector('different', 'model', [1,0], root=other)
        def query(index):
            return self.search([1,0], root=other if index % 2 else self.root)[0]['turn_id']
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(query, range(12))), ['current','different'] * 6)

    def test_database_replacement_at_same_path_invalidates_cache(self):
        self.insert('before-restore', [1,0])
        self.assertEqual(self.search([1,0])[0]['turn_id'], 'before-restore')
        store.db_path().unlink()
        self.insert('after-restore', [0,1])
        self.assertEqual(self.search([1,0]), [])
        self.assertEqual(self.search([0,1])[0]['turn_id'], 'after-restore')

    @unittest.skipUnless(vector_index.available(), 'optional FAISS package not installed')
    def test_hnsw_top24_agrees_with_exact_on_deterministic_fixture(self):
        import numpy as np
        random = np.random.default_rng(20260928)
        vectors = random.normal(size=(512,64)).astype('float32')
        vectors /= np.linalg.norm(vectors,axis=1,keepdims=True)
        with store.connection(write=True) as conn:
            conn.executemany('''INSERT INTO episodes(turn_id,session_id,channel,scope,created_at,
                user_text,assistant_text,vector_key,vector,dimensions) VALUES(?,'s','desktop',
                'project','now','memory','reply','model',?,64)''',
                [(str(i), v.tobytes()) for i,v in enumerate(vectors)])
        query = vectors[17].tolist()
        embeddings.save_settings(enabled=True, embedding_enabled=False, provider_id='', model='', similarityThreshold=0)
        fast = self.search(query)
        with patch.object(vector_index, '_libraries', return_value=None):
            exact = self.search(query)
        self.assertEqual(fast[0]['turn_id'], '17')
        self.assertGreaterEqual(len({r['turn_id'] for r in fast} & {r['turn_id'] for r in exact}) / 24, .95)


if __name__ == '__main__':
    unittest.main()
