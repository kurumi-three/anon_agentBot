"""Harness-owned channel scope, conversation commands and desktop lifecycle."""
from __future__ import annotations

import uuid

from personai.agent.runtime import RuntimeEvents
from personai.channels.route_manager import ConversationPresentation, RouteRequest


class ConversationChannel:
    def __init__(self, service, *, channel: str, workspace_id: str = ''):
        self._service = service
        self._key = service.routes.bind(channel, workspace_id)
        self._policy = service.routes.policy(self.channel)
        self._runner = None
        if self._policy.desktop_delivery:
            from personai.agent.conversation_runner import ConversationRunner
            self._runner = ConversationRunner(channel=self)

    @property
    def channel(self):
        return self._key.channel

    @property
    def workspace_id(self):
        return self._key.workspace_id

    def get_session(self, session_id):
        return self._service.get_session(session_id, channel=self.channel, workspace_id=self.workspace_id)

    def _require_session(self, session_id):
        session = self.get_session(session_id)
        if session is None:
            raise ValueError('会话不存在')
        return session

    def submit(self, content, *, session_id='', emotion_enabled=False,
               client_submit_id='', events=None, title=''):
        callbacks = RuntimeEvents(**{
            name: getattr(events, name, None) for name in (
                'on_started', 'on_delta', 'on_message', 'on_interaction', 'on_error', 'on_finished')
        })
        request = RouteRequest(content, channel=self.channel, workspace_id=self.workspace_id,
            session_id=session_id, title=title, client_submit_id=client_submit_id,
            presentation=ConversationPresentation(emotion_enabled))
        return self._service.dispatch(request, events=callbacks)

    def is_busy(self, session_id):
        return bool(self.get_session(session_id) and self._service.host.has_runtime(session_id))

    def cancel(self, session_id):
        self._require_session(session_id)
        return self._service.host.cancel_session(session_id)

    def cancel_turn(self, session_id, turn_id):
        self._require_session(session_id)
        turn = self._service.host.get_turn(turn_id)
        if not turn or turn.get('session_id') != session_id:
            raise ValueError('轮次不属于当前会话')
        return self._service.host.cancel_turn(turn_id)

    def pending(self, session_id):
        self._require_session(session_id)
        return self._service.host.list_pending_interactions(session_id=session_id)

    def respond_interaction(self, session_id, interaction_id, decision, *, content='', client_submit_id=''):
        self._require_session(session_id)
        if not self._policy.accepts_confirmation:
            raise PermissionError('此渠道不接受工具授权，请在桌宠空间确认')
        payload = next((item for item in self.pending(session_id)
                        if item.get('interactionId') == interaction_id and item.get('status') == 'waiting'), None)
        result = self._service.host.respond_to_interaction(session_id, interaction_id, decision,
            content=content, client_submit_id=client_submit_id or 'desktop:' + uuid.uuid4().hex)
        if result.get('ok') and decision == 'approve' and payload is not None:
            from personai.tools.self_config import remember_approval_if_capability
            remember_approval_if_capability(payload)
        return result

    def latest_reply(self, session_id):
        self._require_session(session_id)
        from personai.agent import sessions
        latest = sessions.message_stats(session_id)['latestVersion']
        rows = sessions.list_messages(session_id, after_version=max(0, latest - 100), limit=100)
        return next((row['content'] for row in reversed(rows)
                     if row['role'] == 'assistant' and row['kind'] in {'response', 'summary'}), '')

    def _desktop_runner(self):
        if not self._policy.desktop_delivery:
            raise ValueError('此渠道通过 submit 和事件收发消息')
        return self._runner

    @property
    def session_id(self):
        return self._runner.session_id if self._runner is not None else ''

    def attach(self, session_id):
        self._require_session(session_id)
        if self.is_busy(session_id):
            raise RuntimeError('请先停止当前对话')
        self._desktop_runner().attach(session_id)

    def reset(self):
        self._desktop_runner().reset()

    def run(self, content, **options):
        return self._desktop_runner().run(content, **options)

    @staticmethod
    def confirmation_question(interaction):
        from personai.tools.voice_confirm import build_confirm_question
        return build_confirm_question(interaction if isinstance(interaction, dict) else {})

    @staticmethod
    def confirmation_reply(text):
        from personai.tools.voice_confirm import approval_from_reply
        return approval_from_reply(text)

    @staticmethod
    def model_info():
        import os
        from personai.providers.provider_client import load_providers
        from personai.common.settings_store import load_provider_settings
        selected = load_provider_settings().selected_provider_id
        providers = [provider for provider in load_providers() if provider.enabled]
        active = next((provider for provider in providers if provider.id == selected), None)
        active = active or next(iter(providers), None)
        if active is not None:
            return {'name': active.name or active.id or '模型', 'model': active.model or '未填写模型'}
        model = os.environ.get('AI_MODEL', '')
        return {'name': '环境变量', 'model': model} if model else None
