"""Additive schema; old learning databases remain readable before first write."""
SCHEMA = '''
CREATE TABLE IF NOT EXISTS learning_assessments (
 id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
 question TEXT NOT NULL, criteria_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'awaiting_answer' CHECK(status IN ('awaiting_answer','awaiting_review','graded','cancelled')),
 answer TEXT NOT NULL DEFAULT '', answer_source_json TEXT NOT NULL DEFAULT '{}',
 results_json TEXT NOT NULL DEFAULT '[]', verdict TEXT NOT NULL DEFAULT '',
 summary TEXT NOT NULL DEFAULT '', next_step TEXT NOT NULL DEFAULT '',
 create_source_json TEXT NOT NULL, grade_source_json TEXT NOT NULL DEFAULT '{}',
 revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS assessment_subject ON learning_assessments(subject_id,updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS assessment_pending_node ON learning_assessments(node_id)
 WHERE status IN ('awaiting_answer','awaiting_review');
'''
