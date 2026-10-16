"""Completed desktop-turn learning owned by Harness, independent of a window."""
from pathlib import Path
import threading

from personai.config import get_personai_dir
from personai.desktop.emotion import parse_leading_emotion
from personai.common.log import get_logger

_log = get_logger('conversation_learning')
_slots = threading.BoundedSemaphore(2)


def learn_turn(user, answer, *, via_voice, workspace_id, data_root):
    from personai.memory import facts, habits

    def stopped():
        return Path(get_personai_dir()).resolve() != data_root

    steps = (
        lambda: facts.capture_urls_from_message(user),
        lambda: facts.extract_from_conversation(user, answer, workspace_id=workspace_id, should_stop=stopped),
        lambda: habits.observe_turn(user, answer, via_voice=via_voice, should_stop=stopped),
    )
    for step in steps:
        if stopped():
            return
        try:
            step()
        except Exception:
            _log.warning('对话学习失败，跳过该步骤', exc_info=True)


def schedule_learning(user, answer, *, via_voice=False, workspace_id=''):
    if not user.strip() or not answer.strip() or not _slots.acquire(blocking=False):
        return
    data_root = Path(get_personai_dir()).resolve()
    answer = parse_leading_emotion(answer)[1]

    def work():
        try:
            learn_turn(user, answer, via_voice=via_voice, workspace_id=workspace_id, data_root=data_root)
        finally:
            _slots.release()

    try:
        threading.Thread(target=work, name='conversation-learning', daemon=True).start()
    except Exception:
        _slots.release()
        raise
