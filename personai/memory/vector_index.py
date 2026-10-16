"""Optional FAISS/HNSW acceleration; SQLite remains the durable source of truth.

Indexes are bounded, process-local derivatives, rebuilt after restart/restore.
Never deserialize a native FAISS binary from a user-supplied backup.
"""
from __future__ import annotations

from collections import OrderedDict
from functools import lru_cache
import heapq
import math
import struct
import threading

from personai.common.log import get_logger

_log = get_logger('memory_vector_index')
_lock = threading.RLock()
_cache = OrderedDict()
MAX_CACHE_BYTES = 128 * 1024 * 1024
MAX_SHARDS = 4
_WHERE = 'channel=? AND scope=? AND vector_key=? AND dimensions=? AND vector IS NOT NULL'


@lru_cache(maxsize=1)
def _libraries():
    try:
        import faiss
        import numpy as np
        return faiss, np
    except (ImportError, OSError):
        return None


def available() -> bool:
    return _libraries() is not None


def clear_cache():
    with _lock:
        _cache.clear()


def cache_status() -> dict:
    with _lock:
        return {'available': available(), 'shards': len(_cache),
                'vectors': sum(c['index'].ntotal for c in _cache.values()),
                'estimatedBytes': sum(c['bytes'] for c in _cache.values())}


def _vector(blob, dimensions):
    if not blob or len(blob) != dimensions * 4:
        return None
    values = struct.unpack('<' + 'f' * dimensions, blob)
    if not all(math.isfinite(v) for v in values):
        return None
    return values


def _exact(conn, query, params, excluded, threshold, limit):
    # No recency cutoff: old relevant memories remain eligible without FAISS.
    best = []
    for row in conn.execute('SELECT * FROM episodes WHERE ' + _WHERE, params):
        if row['turn_id'] in excluded:
            continue
        values = _vector(row['vector'], len(query))
        if values is None:
            continue
        score = sum(a * b for a, b in zip(query, values))
        if score < threshold:
            continue
        item = dict(row)
        item.pop('vector', None)
        item['similarity'] = min(1.0, score)
        entry = (score, row['id'], item)
        if len(best) < limit:
            heapq.heappush(best, entry)
        elif entry[:2] > best[0][:2]:
            heapq.heapreplace(best, entry)
    return [item for _, _, item in sorted(best, reverse=True)]


def _add_rows(conn, params, index, np, after=0):
    cursor = conn.execute('SELECT id,vector FROM episodes WHERE ' + _WHERE + ' AND id>? ORDER BY id', (*params, after))
    while rows := cursor.fetchmany(256):
        valid = [(row['id'], _vector(row['vector'], params[-1])) for row in rows]
        valid = [(identity, vector) for identity, vector in valid if vector is not None]
        if valid:
            vectors = np.asarray([v for _, v in valid], dtype='float32')
            identities = np.asarray([i for i, _ in valid], dtype='int64')
            index.add_with_ids(vectors, identities)


def _get_index(conn, database, params, faiss, np):
    count, latest = conn.execute('SELECT COUNT(*),COALESCE(MAX(id),0) FROM episodes WHERE ' + _WHERE, params).fetchone()
    identity = (str(database), *params)
    if not count:
        _cache.pop(identity, None)
        return None
    # Includes graph edges, vectors, id maps and a conservative object allowance.
    estimated = count * (params[-1] * 4 + 640)
    if estimated > MAX_CACHE_BYTES:
        _cache.pop(identity, None)
        return None
    row = conn.execute("SELECT value FROM memory_meta WHERE key='vector_epoch'").fetchone()
    epoch = row[0] if row else None
    current = _cache.pop(identity, None)
    if current and epoch is not None and current['epoch'] == epoch:
        appended = conn.execute('SELECT COUNT(*) FROM episodes WHERE ' + _WHERE + ' AND id>?', (*params, current['latest'])).fetchone()[0]
        if current['count'] + appended == count:
            if appended:
                _add_rows(conn, params, current['index'], np, current['latest'])
        else:
            current = None  # Older rows were backfilled; rebuild without duplicates.
    else:
        current = None
    while _cache and (len(_cache) >= MAX_SHARDS or sum(c['bytes'] for c in _cache.values()) + estimated > MAX_CACHE_BYTES):
        _cache.popitem(last=False)
    if current is None:
        graph = faiss.IndexHNSWFlat(params[-1], 32, faiss.METRIC_INNER_PRODUCT)
        graph.hnsw.efConstruction = 100
        graph.hnsw.efSearch = 128
        current = {'index': faiss.IndexIDMap2(graph)}
        _add_rows(conn, params, current['index'], np)
    current.update(epoch=epoch, count=count, latest=latest, bytes=estimated)
    if epoch is not None:
        _cache[identity] = current
    return current['index']


def search(conn, database, query, key, *, channel, scope, exclude_turns=(),
           threshold=.55, limit=24, backend='auto'):
    params = (channel, scope, key, len(query))
    excluded = set(exclude_turns)
    libraries = _libraries() if backend != 'exact' else None
    if libraries is not None:
        try:
            faiss, np = libraries
            with _lock:
                # One thread prevents small memory queries from saturating CPU.
                faiss.omp_set_num_threads(1)
                index = _get_index(conn, database, params, faiss, np)
                if index is not None:
                    candidates = min(index.ntotal, max(96, limit + len(excluded)))
                    _, identities = index.search(np.asarray([query], dtype='float32'), candidates)
                    ids = sorted({int(i) for i in identities[0] if i >= 0})
            if index is not None:
                best = []
                for start in range(0, len(ids), 400):
                    part = ids[start:start + 400]
                    # Re-read canonical records in the same SQLite snapshot;
                    # indexes never grant access across scope/model boundaries.
                    rows = conn.execute('SELECT * FROM episodes WHERE ' + _WHERE +
                        ' AND id IN (' + ','.join('?' for _ in part) + ')', (*params, *part))
                    for row in rows:
                        if row['turn_id'] in excluded:
                            continue
                        values = _vector(row['vector'], len(query))
                        if values is None:
                            continue
                        score = sum(a * b for a, b in zip(query, values))
                        if score >= threshold:
                            item = dict(row)
                            item.pop('vector', None)
                            item['similarity'] = min(1.0, score)
                            best.append(item)
                if best:
                    return sorted(best, key=lambda r: (r['similarity'], r['id']), reverse=True)[:limit]
                # Highly repetitive vectors can hide an isolated old memory in
                # an approximate graph. Confirm an empty result by exact scan.
        except Exception as exc:
            clear_cache()
            _log.info('FAISS 检索暂不可用，使用完整向量扫描（%s）', type(exc).__name__)
    return _exact(conn, query, params, excluded, threshold, limit)
