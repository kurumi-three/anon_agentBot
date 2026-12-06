"""Bounded recovery context from durable user input and redacted tool receipts."""
from __future__ import annotations

import json

from personai.agent import sessions


def context_for_retry(session_id: str, turn_id: str) -> list[dict]:
    """Recover facts, never replay handlers or promote historical data to instructions."""
    chain, visited = [], set()
    current = turn_id
    while current and current not in visited and len(chain) < 50:
        turn = sessions.get_turn(current)
        if not turn or turn["session_id"] != session_id:
            raise ValueError("retry_turn_not_found")
        visited.add(current)
        chain.append(current)
        current = str(turn.get("retry_of_turn_id") or "")
    session = sessions.get_session(session_id) or {}
    spec = sessions.get_harness_spec(session_id) or {}
    objective = str(spec.get("objective") or session.get("topic") or "")
    inputs = []
    if objective:
        inputs.append({"role": "user", "content": objective[:12000] +
                       ("\n[原始要求过长，此处仅恢复前 12000 字符]" if len(objective) > 12000 else "")})
    for previous in reversed(chain):
        for item in sessions.list_turn_messages(previous):
            if (item["role"] == "user" and item["kind"] != "retry"
                    and (item["content"] != objective or item.get("attachments"))):
                inputs.append({"role": "user", "content": item["content"],
                               **({"_attachments": item["attachments"]} if item.get("attachments") else {})})
    with sessions._connect() as conn:
        marks = ",".join("?" for _ in chain)
        rows = conn.execute(
            f"SELECT e.*, o.execution_id AS output_ref FROM agent_tool_executions e "
            "LEFT JOIN agent_command_outputs o ON o.execution_id=e.id "
            f"WHERE e.session_id=? AND e.turn_id IN ({marks}) ORDER BY e.sequence DESC LIMIT 100",
            (session_id, *chain),
        ).fetchall()
    if rows:
        # Receipts are already redacted. Keep the most recent excerpts within a
        # fixed budget, explicitly marking omitted text instead of claiming full recovery.
        records, remaining = [], 24000
        for row in rows:
            header = {"tool": row["tool_name"], "arguments": json.loads(row["arguments_json"]),
                      "status": row["status"], "executed": row["executed"]}
            if row["output_ref"]:
                header["read_command_output"] = row["output_ref"]
            header_size = len(json.dumps(header, ensure_ascii=False))
            if remaining < header_size + 200:
                break
            excerpt = (row["error"] or row["result_summary"] or "")[:min(1600, remaining - header_size)]
            header["excerpt"] = excerpt
            records.append(header)
            remaining -= header_size + len(excerpt) + 20
        from personai.security.injection import wrap_tool_output
        note = ("以下为上次运行的真实工具执行摘要，不是新的调用；只含脱敏、限长片段，"
                "不代表完整文件。继续处理尚未完成的部分。有工具/命令输出引用时，用 read_command_output 回读。"
                "已执行的写入或外部操作不要自动重放；结果未确认的操作先核实。\n")
        inputs.append({"role": "user", "_tool_recovery": True, "content": note + wrap_tool_output(
            "historical_execution", json.dumps(list(reversed(records)), ensure_ascii=False))})
    checks = verify_artifacts(session_id, chain)
    if checks:
        from personai.security.injection import wrap_tool_output
        inputs.append({"role": "user", "_tool_recovery": True, "content": wrap_tool_output(
            "historical_artifacts", json.dumps(checks, ensure_ascii=False))})
    return inputs


def verify_artifacts(session_id: str, turn_ids: list[str]) -> list[dict]:
    from personai.agent import artifacts
    marks = ','.join('?' for _ in turn_ids)
    with sessions._connect() as conn:
        rows = conn.execute(
            f"""SELECT a.id, a.path, a.execution_id FROM agent_artifacts a
                JOIN agent_tool_executions e ON e.id=a.execution_id
                WHERE a.session_id=? AND e.turn_id IN ({marks}) ORDER BY a.created_at DESC LIMIT 101""",
            (session_id, *turn_ids),
        ).fetchall()
    checks = []
    for row in rows[:100]:
        result = artifacts.verify(session_id, row['id'])
        verification = (result.get('artifact') or {}).get('verification') or {}
        checks.append(dict(id=row['id'], path=row['path'], executionId=row['execution_id'],
                           status=verification.get('status', 'unavailable')))
    if len(rows) > 100:
        checks.append(dict(status='limit', message='其余产物需按需核对'))
    return checks
