"""One owner-learning job. Admission, cancellation and threads belong to MemoryService."""
from pathlib import Path
from personai.config import get_personai_dir
from personai.common.log import get_logger

_log = get_logger('conversation_learning')


def learn_turn(user, answer, *, via_voice, workspace_id, data_root, complete,
               eligible_episode, commit_guard, should_stop=lambda: False, source_turn_id=''):
    from personai.memory import facts, habits
    if str(workspace_id or '').startswith('qq:group:'):
        return

    def stopped():
        return Path(get_personai_dir()).resolve() != data_root or should_stop()

    def extract():
        from personai.memory import consolidation
        if source_turn_id and consolidation.episode(source_turn_id, root=data_root):
            return consolidation.run_pending(root=data_root, should_stop=stopped, complete=complete,
                eligible_episode=eligible_episode, commit_guard=commit_guard)
        return facts.extract_from_conversation(user, answer, workspace_id=workspace_id,
            should_stop=stopped, pending=True, raise_on_error=True, complete=complete,
            commit_guard=commit_guard, source={'key': source_turn_id} if source_turn_id else None)

    steps = (
        lambda: facts.capture_urls_from_message(user, should_stop=stopped, commit_guard=commit_guard, source_turn_id=source_turn_id) if facts.is_auto_memory_enabled() else 0,
        extract,
        lambda: habits.observe_turn(user, answer, via_voice=via_voice, should_stop=stopped, complete=complete,
            commit_guard=commit_guard, source_turn_id=source_turn_id),
    )
    failures = []
    for step in steps:
        if stopped():
            return
        try:
            result = step()
            if isinstance(result, dict) and result.get('retried'):
                failures.append('consolidation_retry')
            elif isinstance(result, tuple):
                failures.extend(result)
        except Exception as exc:
            failures.append(type(exc).__name__)
            _log.warning('对话学习失败，跳过该步骤（%s）', type(exc).__name__)
    return tuple(failures)
