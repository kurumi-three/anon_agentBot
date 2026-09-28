"""Headless conversational entry point shared by desktop and messaging channels.

Channels own identity checks and delivery. AgentHost owns execution, approvals,
evidence and durable history; conversations never create another runtime.
"""
from __future__ import annotations

from personai.agent.runtime import RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.config import load_app_config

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


def conversation_profile(channel: str, emotion_enabled: bool = False) -> dict:
    if channel not in {'desktop', 'qq'}:
        raise ValueError('Unsupported conversation channel')
    return {'channel': channel, 'emotionEnabled': channel == 'desktop' and bool(emotion_enabled)}


def build_conversation_prompt(user_message: str, profile: dict) -> str:
    from personai.prompt_builder import build_system_prompt
    system = build_system_prompt(user_message=user_message)
    if profile.get('channel') == 'desktop' and profile.get('emotionEnabled'):
        from personai.emotion import emotion_instruction
        system += '\n\n' + emotion_instruction()
    return system


class ConversationService:
    def __init__(self, *, host=None):
        self._host = host

    @property
    def host(self):
        if self._host is None:
            from personai.agent.host import get_agent_host
            self._host = get_agent_host()
        return self._host

    def start(self, content: str, *, channel: str, emotion_enabled: bool = False,
              title: str = '', workspace_id: str = '', client_submit_id: str = '',
              events: RuntimeEvents | None = None) -> dict:
        profile = conversation_profile(channel, emotion_enabled)
        if channel == 'desktop' and not workspace_id:
            from personai import workspaces
            workspace_id = str((workspaces.get_active() or {}).get('id') or '')
        return self.host.start_agent(
            ASSISTANT_TARGET_ID, content=content, title=title,
            kind='chat',
            workspace_id=workspace_id, client_submit_id=client_submit_id, events=events,
            harness_spec={'schemaVersion': 1, 'conversation': profile},
        )

    def send(self, session_id: str, content: str, *, channel: str,
             emotion_enabled: bool = False, client_submit_id: str = '',
             events: RuntimeEvents | None = None) -> dict:
        # Routing/ownership is enforced by the caller (QQ binding or desktop
        # session owner). A channel name is presentation metadata, not authority.
        return self.host.send_input(
            session_id, content, client_submit_id=client_submit_id, events=events,
            conversation=conversation_profile(channel, emotion_enabled),
        )
