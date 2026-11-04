"""Closed approval outcomes. Missing, invalid or failing answerers never allow."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Approval:
    outcome: str
    content: str = ''


def request(interaction, answerer, *, policy='ask'):
    from personai.agent.tool_context import current
    from personai.agent.file_permissions import audit
    try:
        sid, tid = current()
    except ValueError:
        return Approval('unavailable', '审批没有有效的运行轮次')
    try:
        audit(sid, tid, 'approval/asked', {'id': interaction.get('interactionId'), 'policy': policy})
        if policy == 'never':
            result = Approval('rejected', '本会话策略禁止请求授权；操作没有执行')
        elif policy != 'ask' or not callable(answerer):
            result = Approval('unavailable', '审批服务不可用')
        else:
            raw = answerer(interaction)
            if isinstance(raw, dict) and raw.get('decision') == 'approve':
                result = Approval('allowed-once', str(raw.get('content') or ''))
            elif isinstance(raw, dict) and raw.get('decision') in ('reject', 'cancel'):
                result = Approval('cancelled' if raw['decision'] == 'cancel' else 'rejected', str(raw.get('content') or ''))
            else:
                result = Approval('unavailable', '审批返回值不合法')
        current()  # A cancelled/closed turn cannot consume a late answer.
        audit(sid, tid, 'approval/decided', {'id': interaction.get('interactionId'), 'outcome': result.outcome})
        return result
    except Exception:
        return Approval('unavailable', '审批未能完成，操作没有执行')
