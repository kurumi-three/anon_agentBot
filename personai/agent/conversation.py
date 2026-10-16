"""Headless conversational entry point shared by desktop and messaging channels.

Channels own identity checks and delivery. AgentHost owns execution, approvals,
evidence and durable history; conversations never create another runtime.
"""
from __future__ import annotations

from dataclasses import replace
import uuid

from personai.agent.runtime import RuntimeEvents
from personai.config import load_app_config
from personai.channels.route_manager import ConversationPresentation, RouteManager, RouteRequest

DEFAULT_HISTORY_MAX_MESSAGES = 60


def history_limit() -> int:
    try:
        return int(load_app_config().get('chatHistoryMaxMessages', DEFAULT_HISTORY_MAX_MESSAGES))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_HISTORY_MAX_MESSAGES


def tail_history(messages: list[dict]) -> list[dict]:
    limit = history_limit()
    tail = list(messages[-limit:] if limit > 0 else messages)
    while tail and tail[0].get('role') == 'assistant':
        tail.pop(0)
    return tail


def build_conversation_prompt(user_message: str, profile: dict) -> str:
    from personai.prompts.prompt_builder import build_system_prompt
    system = build_system_prompt(user_message=user_message)
    if profile.get('channel') == 'desktop' and profile.get('emotionEnabled'):
        from personai.desktop.emotion import emotion_instruction
        system += '\n\n' + emotion_instruction()
    return system


class ConversationService:
    def __init__(self, *, host=None, route_manager: RouteManager | None = None):
        self._host = host
        self.routes = route_manager if route_manager is not None else RouteManager()

    @property
    def host(self):
        if self._host is None:
            from personai.agent.host import get_agent_host
            self._host = get_agent_host()
        return self._host

    def get_session(self, session_id: str, *, channel: str, workspace_id: str = '') -> dict | None:
        key = self.routes.bind(channel, workspace_id)
        session = self.host.get_session(session_id)
        if session is not None:
            self.routes.validate_session(key, session, self.host.get_harness_spec(session_id))
        return session

    def dispatch(self, request: RouteRequest, *, events: RuntimeEvents | None = None) -> dict:
        """Resolve once, then use Host's existing execution and idempotency."""
        if not isinstance(request, RouteRequest):
            raise TypeError('request must be RouteRequest')
        self.routes.bind(request.channel, request.workspace_id)
        session, spec = None, None
        if request.session_id:
            session = self.host.get_session(request.session_id)
            if session is not None:
                spec = self.host.get_harness_spec(request.session_id)
        elif request.channel == 'desktop' and not request.workspace_id:
            from personai.workspace import workspaces
            request = replace(request, workspace_id=str((workspaces.get_active() or {}).get('id') or ''))
        route = self.routes.resolve(request, session=session, harness_spec=spec)
        submit_id = request.client_submit_id or route.key.channel + ':' + uuid.uuid4().hex
        if request.session_id:
            return self.host.send_input(request.session_id, request.content,
                client_submit_id=submit_id, events=events, conversation=route.conversation_profile())
        return self.host.start_agent(
            route.target_id, content=request.content, title=route.title, kind='chat',
            workspace_id=route.key.workspace_id, client_submit_id=submit_id, events=events,
            harness_spec={'schemaVersion': 1, 'conversation': route.conversation_profile()},
        )

    def start(self, content: str, *, channel: str, emotion_enabled: bool = False,
              title: str = '', workspace_id: str = '', client_submit_id: str = '',
              events: RuntimeEvents | None = None) -> dict:
        return self.dispatch(RouteRequest(content, channel=channel, workspace_id=workspace_id,
            title=title, client_submit_id=client_submit_id,
            presentation=ConversationPresentation(emotion_enabled)), events=events)

    def send(self, session_id: str, content: str, *, channel: str,
             workspace_id: str = '', emotion_enabled: bool = False, client_submit_id: str = '',
             events: RuntimeEvents | None = None) -> dict:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError('会话不存在')
        return self.dispatch(RouteRequest(content, channel=channel, workspace_id=workspace_id,
            session_id=session_id, client_submit_id=client_submit_id,
            presentation=ConversationPresentation(emotion_enabled)), events=events)
