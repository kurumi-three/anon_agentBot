"""Synthetic retrieval benchmark; no user memory, model or external service."""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--rows', type=int, default=10000)
    parser.add_argument('--dimensions', type=int, default=128)
    parser.add_argument('--queries', type=int, default=16)
    args = parser.parse_args()
    if not 100 <= args.rows <= 100000 or not 8 <= args.dimensions <= 1024 or not 1 <= args.queries <= 100:
        parser.error('Use rows 100..100000, dimensions 8..1024, queries 1..100')
    with tempfile.TemporaryDirectory(prefix='personai-memory-benchmark-') as directory:
        os.environ['PERSONAI_DATA_DIR'] = directory
        from personai.memory import store, vector_index
        if not vector_index.available():
            raise SystemExit('Install requirements-memory.txt to benchmark FAISS.')
        import numpy as np
        rng = np.random.default_rng(20260928)
        vectors = rng.normal(size=(args.rows, args.dimensions)).astype('float32')
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        with store.connection(write=True) as conn:
            conn.executemany('''INSERT INTO episodes(turn_id,session_id,channel,scope,created_at,
                user_text,assistant_text,vector_key,vector,dimensions) VALUES(?,'s','desktop',
                'benchmark','now','synthetic','synthetic','model',?,?)''',
                [(str(i), vector.tobytes(), args.dimensions) for i, vector in enumerate(vectors)])
        queries = vectors[rng.integers(0, args.rows, args.queries)]
        def search(vector, backend):
            with store.connection() as conn:
                return vector_index.search(conn, store.db_path(), vector.tolist(), 'model',
                    channel='desktop', scope='benchmark', threshold=0, backend=backend)
        start = time.perf_counter()
        search(queries[0], 'auto')
        build_ms = (time.perf_counter() - start) * 1000
        exact_ms, ann_ms, recalls = [], [], []
        for query in queries:
            start = time.perf_counter()
            fast = search(query, 'auto')
            ann_ms.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            exact = search(query, 'exact')
            exact_ms.append((time.perf_counter() - start) * 1000)
            recalls.append(len({r['id'] for r in fast} & {r['id'] for r in exact}) / len(exact))
        print(json.dumps({'rows': args.rows, 'dimensions': args.dimensions, 'queries': args.queries,
            'buildAndFirstQueryMs': round(build_ms, 2),
            'warmHnswMedianMs': round(statistics.median(ann_ms), 2),
            'exactMedianMs': round(statistics.median(exact_ms), 2),
            'recallAt24': round(statistics.mean(recalls), 4),
            'cacheEstimatedMiB': round(vector_index.cache_status()['estimatedBytes'] / 1024**2, 2)}, indent=2))
        vector_index.clear_cache()
        logging.shutdown()


if __name__ == '__main__':
    main()
