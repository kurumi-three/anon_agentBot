"""Owner-only learning scheduled once by Host after a successful durable turn."""
from pathlib import Path
import threading
import time

from personai.config import get_personai_dir
from personai.desktop.emotion import parse_leading_emotion
from personai.common.log import get_logger

_log = get_logger('conversation_learning')
_slots = threading.BoundedSemaphore(2)
_lock = threading.RLock()
_threads = set()
_stop = threading.Event()


def start():
    with _lock:
        if not _threads:
            _stop.clear()


def shutdown(timeout=2.0):
    _stop.set()
    deadline = time.monotonic() + timeout
    with _lock:
        workers = list(_threads)
    for worker in workers:
        if worker is not threading.current_thread():
            worker.join(max(0, deadline - time.monotonic()))


def _eligible(session, profile):
    from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID
    if (not session or session.get('kind') != 'chat' or session.get('parent_session_id')
            or session.get('agent_target_id') != ASSISTANT_TARGET_ID or not isinstance(profile, dict)):
        return False
    workspace = str(session.get('workspace_id') or '')
    if workspace.startswith('qq:group:') or profile.get('groupId') or profile.get('senderId'):
        return False
    channel = profile.get('channel')
    if channel in {'desktop', 'pet'}:
        return not workspace.startswith('qq:')
    if channel == 'qq':
        from personai.channels.qq_channel import load_qq_settings
        qq = load_qq_settings(with_token=False)
        return bool(qq.bot_id and qq.owner_id and qq.bot_id != qq.owner_id
                    and workspace == f'qq:{qq.bot_id}:{qq.owner_id}')
    return False


def schedule_completed_turn(session_id, turn_id, profile=None):
    """Use persisted messages and canonical scope, never an arbitrary callback body."""
    from personai.agent import sessions
    from personai.agent.tool_evidence import redact_text
    try:
        root = get_personai_dir().resolve()
        with sessions.read_snapshot():
            session = sessions.get_session(session_id)
            turn = sessions.get_turn(turn_id)
            saved = (sessions.get_harness_spec(session_id) or {}).get('conversation')
            active = profile if isinstance(profile, dict) else saved
            if (not turn or turn['session_id'] != session_id or turn['status'] != 'completed'
                    or not _eligible(session, saved) or not _eligible(session, active)):
                return
            rows = sessions.list_turn_messages(turn_id)
        user = '\n'.join(str(r['content']) for r in rows if r['role'] == 'user')
        answers = [str(r['content']) for r in rows if r['role'] == 'assistant' and r['kind'] == 'response']
        if not answers:
            return

        def stopped():
            if _stop.is_set() or get_personai_dir().resolve() != root:
                return True
            # Deleting the source or changing the QQ owner also revokes pending learning.
            return (not _eligible(session, active)
                    or not sessions.completed_turn_exists(session_id, turn_id, root=root))

        schedule_learning(redact_text(user, limit=4000), redact_text(answers[-1], limit=6000),
            workspace_id=str(session.get('workspace_id') or ''),
            via_voice=active.get('viaVoice') is True, should_stop=stopped, source_turn_id=turn_id)
    except Exception as exc:
        _log.warning('无法安排已完成对话的学习（%s）', type(exc).__name__)


def learn_turn(user, answer, *, via_voice, workspace_id, data_root, should_stop=lambda: False, source_turn_id=''):
    from personai.memory import facts, habits
    if str(workspace_id or '').startswith('qq:group:'):
        return

    def stopped():
        return _stop.is_set() or Path(get_personai_dir()).resolve() != data_root or should_stop()

    def extract():
        from personai.memory import consolidation
        if source_turn_id and consolidation.episode(source_turn_id, root=data_root):
            return consolidation.run_pending(root=data_root, should_stop=stopped)
        return facts.extract_from_conversation(user, answer, workspace_id=workspace_id,
                                               should_stop=stopped, pending=True)

    steps = (
        lambda: facts.capture_urls_from_message(user) if facts.is_auto_memory_enabled() else 0,
        extract,
        lambda: habits.observe_turn(user, answer, via_voice=via_voice, should_stop=stopped),
    )
    for step in steps:
        if stopped():
            return
        try:
            step()
        except Exception as exc:
            _log.warning('对话学习失败，跳过该步骤（%s）', type(exc).__name__)


def schedule_learning(user, answer, *, via_voice=False, workspace_id='', should_stop=lambda: False, source_turn_id=''):
    if not user.strip() or not answer.strip() or should_stop():
        return
    data_root = Path(get_personai_dir()).resolve()
    answer = parse_leading_emotion(answer)[1]

    def work():
        try:
            learn_turn(user, answer, via_voice=via_voice, workspace_id=workspace_id,
                       data_root=data_root, should_stop=should_stop, source_turn_id=source_turn_id)
        finally:
            with _lock:
                _threads.discard(worker)
            _slots.release()

    with _lock:
        if _stop.is_set() or not _slots.acquire(blocking=False):
            return
        worker = threading.Thread(target=work, name='conversation-learning', daemon=True)
        _threads.add(worker)
        try:
            worker.start()
        except Exception:
            _threads.discard(worker)
            _slots.release()
            raise
