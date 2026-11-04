"""Immutable delivery manifests over actual receipts, with explicit verification."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import uuid

from personai.agent import sessions, artifacts
from personai.agent.tool_evidence import redact_text
from personai.common import event_bus
from personai.tools.policy import load_tools_config

_gate = threading.BoundedSemaphore(2)
STATES = {'pending': '待校验', 'ready': '待验收', 'accepted': '验收通过', 'needs_changes': '需要修改'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS agent_deliveries (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
 turn_id TEXT NOT NULL, title TEXT NOT NULL, items_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', revision INTEGER NOT NULL DEFAULT 1,
 checks_json TEXT NOT NULL DEFAULT '[]', note TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, checked_at TEXT NOT NULL DEFAULT '', reviewed_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS delivery_session ON agent_deliveries(session_id,created_at);
CREATE TABLE IF NOT EXISTS agent_delivery_events (
 sequence INTEGER PRIMARY KEY, delivery_id TEXT NOT NULL REFERENCES agent_deliveries(id) ON DELETE CASCADE,
 action TEXT NOT NULL, status TEXT NOT NULL, checks_json TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL);
'''


class Conflict(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _text(value, label, size):
    if not isinstance(value, str) or not value.strip() or len(value) > size:
        raise ValueError(f'{label}不能为空且最多 {size} 字')
    return value.strip()


def _exists(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='agent_deliveries'").fetchone() is not None


def _latest(conn, sid):
    return conn.execute('SELECT id,status FROM agent_turns WHERE session_id=? ORDER BY rowid DESC LIMIT 1', (sid,)).fetchone()


def _decode(conn, row):
    item = dict(row)
    item['items'] = json.loads(item.pop('items_json'))
    item['checks'] = json.loads(item.pop('checks_json'))
    latest = _latest(conn, item['session_id'])
    item['stale'] = latest is None or latest['id'] != item['turn_id']
    item['source_status'] = latest['status'] if latest else 'missing'
    return item


def _get(conn, sid, did, revision=None):
    row = conn.execute('SELECT * FROM agent_deliveries WHERE session_id=? AND id=?', (sid, did)).fetchone() if _exists(conn) else None
    if row is None:
        raise ValueError('当前会话没有这份交付清单')
    if revision is not None and (type(revision) is not int or row['revision'] != revision):
        raise Conflict('交付清单已变化，请刷新后重试')
    return _decode(conn, row)


def _assessment(aid, sid):
    from personai.learning import store, assessments
    with store.connection() as conn:
        row = conn.execute('SELECT subject_id FROM learning_assessments WHERE id=?', (aid,)).fetchone() if assessments.exists(conn) else None
        if row is None:
            raise ValueError('学习评估记录不存在')
        record = assessments._get(conn, row['subject_id'], aid)
        if record['status'] != 'graded' or record['grade_source'].get('session_id') != sid:
            raise ValueError('评估未完成或不是本会话生成的评估结论')
        return {k: record[k] for k in ('id','subject_id','node_id','question','criteria','answer','results',
                'verdict','summary','next_step','revision','grade_source','answer_source')}


def _owned_record_ids(sid=None):
    from personai.learning import store, assessments
    with store.connection() as conn:
        if not assessments.exists(conn):
            return []
        if sid is not None:
            rows = conn.execute("SELECT id FROM learning_assessments WHERE status='graded' AND json_extract(grade_source_json,'$.session_id')=? ORDER BY rowid DESC LIMIT 100", (sid,))
            return [r['id'] for r in rows]
        rows = conn.execute("SELECT DISTINCT json_extract(grade_source_json,'$.session_id') AS sid FROM learning_assessments WHERE status='graded' AND json_extract(grade_source_json,'$.session_id')<>'' LIMIT 100")
        return [r['sid'] for r in rows]


def outputs(sid):
    if not sessions.get_session(sid):
        raise ValueError('会话不存在')
    values = []
    for item in artifacts.page(sid, limit=100)['items']:
        values.append({'kind': 'file', 'id': item['id'], 'label': item['path'], 'size_bytes': item['size_bytes']})
    for aid in _owned_record_ids(sid):
        record = _assessment(aid, sid)
        values.append({'kind': 'assessment', 'id': aid, 'label': '学习评估：' + record['question'][:100]})
    return values


def create(sid, title, outputs, *, turn_id=None):
    title = redact_text(_text(title, '交付标题', 160), limit=160)
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 20:
        raise ValueError('每份清单需要 1—20 项已生成成果')
    items, seen = [], set()
    for value in outputs:
        if not isinstance(value, dict) or set(value) != {'kind', 'id'}:
            raise ValueError('成果只接受 kind 和已登记的 id，不能自报路径、哈希或检查结果')
        kind, oid = value['kind'], _text(value['id'], '成果 ID', 120)
        if kind not in ('file', 'assessment') or (kind, oid) in seen:
            raise ValueError('成果类型无效或重复')
        seen.add((kind, oid))
        if kind == 'file':
            receipt = artifacts.get(sid, oid)
            if receipt is None:
                raise ValueError('文件成果不存在或不属于当前会话')
            from personai.agent.tool_evidence import execution
            origin = execution(sid, receipt['execution_id'])
            if not origin or origin['status'] != 'completed' or origin['executed'] is not True:
                raise ValueError('文件缺少已完成的真实工具执行记录')
            item = {'kind': kind, 'id': oid, 'label': receipt['path'], 'sha256': receipt['sha256'],
                    'size_bytes': receipt['size_bytes'], 'execution_id': receipt['execution_id']}
        else:
            record = _assessment(oid, sid)
            item = {'kind': kind, 'id': oid, 'label': '学习评估：' + record['question'][:100],
                    'sha256': _hash(record), 'subject_id': record['subject_id'], 'record_revision': record['revision']}
        items.append(item)
    stamp, did = _now(), uuid.uuid4().hex
    with sessions._write_lock, sessions._connect() as conn:
        conn.executescript(SCHEMA)
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM agent_sessions WHERE id=?', (sid,)).fetchone() is None:
            raise ValueError('会话已不存在')
        latest = _latest(conn, sid)
        if not latest or (turn_id is not None and latest['id'] != turn_id):
            raise Conflict('会话轮次已变化，请在当前轮次重新准备清单')
        if latest['status'] not in ('running', 'completed', 'waiting', 'waiting_input'):
            raise ValueError('失败、取消或中断的轮次不能提交交付清单')
        if conn.execute('SELECT COUNT(*) FROM agent_deliveries WHERE session_id=?', (sid,)).fetchone()[0] >= 100:
            raise ValueError('本会话交付清单已达 100 份，请先整理')
        conn.execute('INSERT INTO agent_deliveries(id,session_id,turn_id,title,items_json,created_at) VALUES(?,?,?,?,?,?)',
                     (did, sid, latest['id'], title, _json(items), stamp))
        return _get(conn, sid, did)


def get(sid, did):
    with sessions._connect() as conn:
        result = _get(conn, sid, did)
        result['history'] = [dict(r) for r in conn.execute('SELECT action,status,note,created_at FROM agent_delivery_events WHERE delivery_id=? ORDER BY sequence DESC LIMIT 30', (did,))]
        return result


def list_for_session(sid):
    with sessions._connect() as conn:
        if not _exists(conn):
            return []
        return [_decode(conn, r) for r in conn.execute('SELECT * FROM agent_deliveries WHERE session_id=? ORDER BY rowid DESC LIMIT 100', (sid,))]


def overview():
    record_sessions = _owned_record_ids()
    with sessions._connect() as conn:
        ids = {r[0] for r in conn.execute('SELECT DISTINCT session_id FROM agent_artifacts')}
        ids.update(record_sessions)
        if _exists(conn):
            ids.update(r[0] for r in conn.execute('SELECT DISTINCT session_id FROM agent_deliveries'))
        if not ids:
            return []
        # Bound lookup size, retaining the most recently updated available sessions.
        rows = conn.execute('SELECT id,title,kind,status FROM agent_sessions ORDER BY updated_at DESC LIMIT 1000').fetchall()
        return [dict(r) for r in rows if r['id'] in ids][:100]


def _check_item(sid, item, *, preview=False):
    result = {'kind': item['kind'], 'id': item['id'], 'label': item['label'], 'ok': False, 'message': ''}
    try:
        if item['kind'] == 'file':
            receipt = artifacts.get(sid, item['id'])
            if not receipt or receipt['sha256'] != item['sha256'] or receipt['size_bytes'] != item['size_bytes']:
                raise ValueError('原始工具收据已不存在或变化')
            from personai.agent.tool_evidence import execution
            origin = execution(sid, receipt['execution_id'])
            if not origin or origin['status'] != 'completed' or origin['executed'] is not True:
                raise ValueError('来源工具未成功完成')
            checked = artifacts._check(receipt, load_tools_config(), keep_data=True)
            if checked['status'] != 'matches':
                raise ValueError(checked['message'])
            data = checked.pop('data')
            suffix = Path(receipt['path']).suffix.lower()
            if suffix not in ('.md', '.markdown', '.txt', '.json'):
                raise ValueError('当前只校验 UTF-8 文本、Markdown 和 JSON，请使用对应格式交付')
            try:
                body = data.decode('utf-8-sig')
                if not body.strip() or '\x00' in body:
                    raise ValueError('交付文件为空或含二进制内容')
                if suffix == '.json':
                    def reject_constant(value):
                        raise ValueError('JSON 不接受 ' + value)
                    json.loads(body, parse_constant=reject_constant)
            except UnicodeError as exc:
                raise ValueError('文件不是有效 UTF-8 文本') from exc
            result.update(ok=True, message='与工具收据一致，文件格式有效；内容质量仍需验收')
        else:
            from personai.learning.assessments import _check_results
            record = _assessment(item['id'], sid)
            if _hash(record) != item['sha256']:
                raise ValueError('学习评估记录已变化，不再是提交时的版本')
            _, verdict = _check_results(record['criteria'], record['answer'], record['results'])
            if verdict != record['verdict']:
                raise ValueError('评估逐项结果与总体结论不一致')
            body = json.dumps(record, ensure_ascii=False, indent=2)
            result.update(ok=True, message='评估来源、版本和引用结构有效；不表示模型判分必然正确')
        if preview:
            result['content'] = body[:10000]
            result['truncated'] = len(body) > 10000
    except (ValueError, OSError, KeyError) as exc:
        result['message'] = redact_text(str(exc), limit=500)
    return result


def preview(sid, did, index):
    item = get(sid, did)
    if type(index) is not int or not 0 <= index < len(item['items']):
        raise ValueError('成果序号无效')
    return _check_item(sid, item['items'][index], preview=True)


def review(sid, did, *, revision, decision='check', note=''):
    if type(revision) is not int or revision < 1 or decision not in ('check', 'accept', 'reject'):
        raise ValueError('无效的验收请求')
    if decision != 'check':
        note = redact_text(_text(note, '验收说明', 1500), limit=1500)
    else:
        note = ''
    if not _gate.acquire(blocking=False):
        raise Conflict('已有交付校验正在执行，请稍后重试')
    try:
        item = get(sid, did)
        if item['revision'] != revision:
            raise Conflict('交付记录已变化，请刷新后重试')
        if item['stale'] or item['source_status'] != 'completed':
            raise Conflict('只验收当前已完成轮次的交付；请等待生成结束，或为新轮次提交新清单')
        checks = [_check_item(sid, output) for output in item['items']] if decision != 'reject' else item['checks']
        valid = bool(checks) and all(c['ok'] for c in checks)
        # Accept always rechecks current bytes/record revisions; a previous green check is not enough.
        status = ('needs_changes' if decision == 'reject' or not valid else
                  'accepted' if decision == 'accept' or item['status'] == 'accepted' else 'ready')
        stamp = _now()
        with sessions._write_lock, sessions._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            fresh = _get(conn, sid, did, revision)
            if fresh['stale'] or fresh['source_status'] != 'completed':
                raise Conflict('校验期间会话已经进入新轮次，未保存验收结论')
            conn.execute('UPDATE agent_deliveries SET status=?,checks_json=?,note=?,revision=revision+1,checked_at=?,reviewed_at=? WHERE id=?',
                (status, _json(checks), item['note'] if decision == 'check' else note,
                 stamp if decision != 'reject' else item['checked_at'], stamp if decision != 'check' else item['reviewed_at'], did))
            conn.execute('INSERT INTO agent_delivery_events(delivery_id,action,status,checks_json,note,created_at) VALUES(?,?,?,?,?,?)',
                         (did, decision, status, _json(checks), note, stamp))
        event_bus.publish('agent.delivery.updated', {'sessionId': sid, 'deliveryId': did}, source='delivery')
        return get(sid, did)
    finally:
        _gate.release()
