"""Harness desktop-turn lifecycle, approvals, cancellation and completion hooks."""
from __future__ import annotations

import queue
import threading
import time
import uuid

from personai.agent.runtime import RuntimeLaunchError
from personai.channels.conversation_contracts import ConversationEvents


def request_desktop_confirmation(interaction, *, notify, via_voice, should_stop):
    """Bridge the existing text/voice confirmation UI to Host's pending request."""
    from personai.tools.policy import load_selfconfig_config
    from personai.tools.self_config import precheck_capability_confirmation
    from personai.tools.voice_confirm import rejected

    if should_stop():
        return {'decision': 'cancel'}
    fast = precheck_capability_confirmation(interaction)
    if fast is not None:
        return fast
    try:
        timeout = load_selfconfig_config().confirm_timeout_seconds
    except Exception:
        timeout = 25.0
    if not via_voice:
        timeout = max(timeout, 60.0)
    box, answered = {}, threading.Event()
    if should_stop():
        return {'decision': 'cancel'}
    notify(interaction, box, answered)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if should_stop() or box.get('expired'):
                return {'decision': 'cancel'}
            if answered.wait(0.1):
                if should_stop() or box.get('expired'):
                    return {'decision': 'cancel'}
                response = box.get('approval')
                return response if isinstance(response, dict) else rejected('确认失败')
            if time.monotonic() >= deadline:
                box['timeout'] = True
                return rejected(
                    f'等了 {int(timeout)} 秒没有得到明确回答，操作没有执行。'
                    '不要再次调用这个工具，也不要说已经完成；'
                    '直接告诉用户你在等确认但没等到，需要的话让用户再说一次。'
                )
    finally:
        box['expired'] = True


class ConversationRunner:
    """One desktop conversation per panel, with a bounded pending-event queue.

    run() is called on the UI's worker thread. It submits through AgentHost,
    forwards output, and relays confirmation responses. It never owns a model
    handle. Each call has isolated callbacks, so late output cannot leak into
    the next turn after cancellation.
    """
    def __init__(self, *, channel):
        self.channel = channel
        self.session_id = ''
        self._lock = threading.Lock()

    def attach(self, session_id):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('请先停止当前对话')
        try:
            self.session_id = session_id
        finally:
            self._lock.release()

    def reset(self):
        """Clear the live conversation context; historical records stay in archives."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('请先停止当前对话')
        try:
            self.session_id = ''
        finally:
            self._lock.release()

    def run(self, content, *, cancel_event, on_delta, notify_confirmation,
            emotion_enabled=False, via_voice=False, on_reset=lambda: None,
            attachments=None):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('上一轮对话尚未结束')
        finished = threading.Event()
        pending = queue.Queue(maxsize=16)
        result = {'text': '', 'status': '', 'error': ''}
        owned_turn_id = ''
        try:
            if cancel_event.is_set():
                return '', True

            def delta(text):
                if not finished.is_set() and not cancel_event.is_set():
                    on_delta(text)

            def message(text):
                result['text'] = text

            def error(text):
                result['error'] = text

            def finish(status):
                result['status'] = status
                finished.set()

            def interaction(payload):
                if finished.is_set() or cancel_event.is_set():
                    return
                if payload.get('type') == 'response_reset':
                    on_reset()
                elif payload.get('type') == 'confirmation' and payload.get('status') == 'waiting':
                    try:
                        pending.put_nowait(dict(payload))
                    except queue.Full:
                        error('待确认事件过多，本轮已停止')
                        cancel_event.set()

            events = ConversationEvents(on_delta=delta, on_message=message,
                on_interaction=interaction, on_error=error, on_finished=finish)
            channel = self.channel
            if self.session_id and channel.get_session(self.session_id) is None:
                self.session_id = ''  # The user deleted the finished archive.
            try:
                submitted = channel.submit(content, session_id=self.session_id,
                    emotion_enabled=emotion_enabled, events=events,
                    attachments=attachments,
                    client_submit_id=channel.channel + ':' + uuid.uuid4().hex)
                self.session_id = submitted['sessionId']
                owned_turn_id = submitted['turnId']
            except RuntimeLaunchError as exc:
                # Keep the failed attempt in the same archive; retry gets a new
                # turn and will not feed failed prompts back into model history.
                self.session_id = exc.session_id or self.session_id
                raise

            while not finished.is_set():
                if cancel_event.is_set():
                    channel.cancel_turn(self.session_id, owned_turn_id)
                    break
                try:
                    payload = pending.get(timeout=0.05)
                except queue.Empty:
                    continue
                iid = payload.get('interactionId', '')

                def no_longer_waiting():
                    return (cancel_event.is_set() or finished.is_set() or not any(
                        item['interactionId'] == iid and item['status'] == 'waiting'
                        for item in channel.pending(self.session_id)))

                approval = request_desktop_confirmation(payload,
                    notify=notify_confirmation, via_voice=via_voice, should_stop=no_longer_waiting)
                if no_longer_waiting():
                    continue  # Resolved in the room, cancelled, or an old turn.
                decision = approval.get('decision', 'reject')
                if decision == 'cancel':
                    cancel_event.set()
                    continue
                outcome = channel.respond_interaction(self.session_id, iid, decision,
                    content=approval.get('content', ''), client_submit_id=channel.channel + ':' + uuid.uuid4().hex)
                if not outcome.get('ok') and not no_longer_waiting():
                    raise RuntimeError('确认未能提交，本轮已停止')

            cancelled = cancel_event.is_set() or result['status'] == 'cancelled'
            if not cancelled and result['status'] != 'completed':
                raise RuntimeError(result['error'] or '本轮对话未完成，请查看运行记录')
            if not cancelled:
                from personai.agent.conversation_learning import schedule_learning
                try:
                    session = channel.get_session(self.session_id)
                    if session is not None:
                        schedule_learning(content, result['text'], via_voice=via_voice,
                                          workspace_id=str(session.get('workspace_id') or ''))
                except Exception:
                    from personai.common.log import get_logger
                    get_logger('conversation').warning('无法安排对话学习', exc_info=True)
            return result['text'], cancelled
        except Exception:
            if owned_turn_id and not finished.is_set():
                self.channel.cancel_turn(self.session_id, owned_turn_id)
            raise
        finally:
            # Also closes observers when launch fails or the view shuts down.
            finished.set()
            self._lock.release()
