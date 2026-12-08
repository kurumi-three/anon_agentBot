"""Durable owner-share scheduling and receipts in the existing QQ database."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime


class ProactiveStore:
    def __init__(self, store):
        self.store = store
        with store.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS owner_share_schedule (
                    bot TEXT NOT NULL, peer TEXT NOT NULL, born REAL NOT NULL,
                    next_at REAL NOT NULL, PRIMARY KEY(bot, peer));
                CREATE TABLE IF NOT EXISTS owner_shares (
                    id TEXT PRIMARY KEY, bot TEXT NOT NULL, peer TEXT NOT NULL,
                    topic TEXT NOT NULL, created REAL NOT NULL,
                    outcome TEXT NOT NULL DEFAULT 'evaluating',
                    material TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
                    context_used INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(bot, peer, topic));
                CREATE INDEX IF NOT EXISTS owner_shares_recent ON owner_shares(bot, peer, created);
            """)

    def due(self, bot, peer, now):
        with self.store.connect() as conn:
            conn.execute('INSERT OR IGNORE INTO owner_share_schedule VALUES(?,?,?,?)',
                         (bot, peer, now, now + 15 * 60))
            row = conn.execute('SELECT * FROM owner_share_schedule WHERE bot=? AND peer=?',
                               (bot, peer)).fetchone()
            return now >= row['next_at']

    def idle(self, bot, peer, now):
        with self.store.connect() as conn:
            row = conn.execute('SELECT born FROM owner_share_schedule WHERE bot=? AND peer=?',
                               (bot, peer)).fetchone()
            latest = conn.execute('SELECT MAX(created) FROM inbox WHERE bot=? AND peer=?',
                                  (bot, peer)).fetchone()[0]
        return row is not None and now - max(row['born'], latest or 0) >= 40 * 60

    def recent_materials(self, bot, peer, now):
        with self.store.connect() as conn:
            rows = conn.execute('SELECT material FROM owner_shares WHERE bot=? AND peer=? AND created>=?',
                                (bot, peer, now - 30 * 86400)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def reserve(self, bot, peer, material, now, gap):
        """One transaction elects an evaluator and advances the persistent schedule."""
        topic = material['topic']
        key = 'owner-share:' + hashlib.sha256(f'{bot}/{peer}/{topic}'.encode()).hexdigest()
        midnight = datetime.fromtimestamp(now).astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT next_at FROM owner_share_schedule WHERE bot=? AND peer=?',
                               (bot, peer)).fetchone()
            count = conn.execute('SELECT COUNT(*) FROM owner_shares WHERE bot=? AND peer=? AND created>=?',
                                 (bot, peer, midnight)).fetchone()[0]
            if row is None or now < row['next_at'] or count >= 3:
                return ''
            inserted = conn.execute(
                'INSERT OR IGNORE INTO owner_shares(id,bot,peer,topic,created,material) VALUES(?,?,?,?,?,?)',
                (key, bot, peer, topic, now, json.dumps(material, ensure_ascii=False))).rowcount
            if not inserted:
                return ''
            conn.execute('UPDATE owner_share_schedule SET next_at=? WHERE bot=? AND peer=?',
                         (now + gap, bot, peer))
        return key

    def finish(self, key, outcome):
        with self.store.connect() as conn:
            conn.execute("UPDATE owner_shares SET outcome=? WHERE id=? AND outcome='evaluating'", (outcome, key))

    def enqueue(self, key, text, now):
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute("SELECT * FROM owner_shares WHERE id=? AND outcome='evaluating'", (key,)).fetchone()
            if row is None:
                return False
            conn.execute("INSERT INTO outbox(id,bot,peer,content,created,kind,expires) VALUES(?,?,?,?,?,'proactive',?)",
                         (key, row['bot'], row['peer'], text, now, now + 10 * 60))
            conn.execute("UPDATE owner_shares SET outcome='queued',content=? WHERE id=?", (text, key))
        return True

    def context(self, bot, peer, now, receipt=''):
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT s.id,s.content FROM owner_shares s JOIN outbox o ON o.id=s.id "
                "WHERE s.bot=? AND s.peer=? AND o.state='sent' AND o.receipt_id<>'' "
                "AND s.created>=? AND ((?='' AND s.context_used=0) OR o.receipt_id=?) "
                'ORDER BY s.created DESC LIMIT 3', (bot, peer, now - 86400, receipt, receipt)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def consume_context(self, keys):
        with self.store.connect() as conn:
            conn.executemany('UPDATE owner_shares SET context_used=1 WHERE id=?', ((key,) for key in keys))
