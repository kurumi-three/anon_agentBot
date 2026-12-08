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


def is_group_profile(profile: dict | None) -> bool:
    data = profile or {}
    return (
        data.get("channel") == "qq"
        and bool(data.get("groupId") or str(data.get("senderId") or "").startswith("group:"))
    )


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

    def dispatch(self, request: RouteRequest, *, events: RuntimeEvents | None = None,
                 pause_on_tool_budget: bool = False, goal_round_limit: int = 0,
                 reasoning_effort: str = "default") -> dict:
        """Resolve once, then use Host's existing execution and idempotency."""
        if not isinstance(request, RouteRequest):
            raise TypeError('request must be RouteRequest')
        self.routes.bind(request.channel, request.workspace_id)
        session, spec = None, None
        if request.session_id:
            session = self.host.get_session(request.session_id)
            if session is not None:
                spec = self.host.get_harness_spec(request.session_id)
        elif request.channel in {'desktop', 'pet'} and not request.workspace_id:
            from personai.workspace import workspaces
            request = replace(request, workspace_id=str((workspaces.get_active() or {}).get('id') or ''))
        route = self.routes.resolve(request, session=session, harness_spec=spec)
        submit_id = request.client_submit_id or route.key.channel + ':' + uuid.uuid4().hex
        profile = route.conversation_profile()
        if route.key.channel == 'desktop' and request.content.lstrip().startswith('[编程]'):
            profile['modelPurpose'] = 'coding'
        if request.via_voice and route.key.channel in {'desktop', 'pet'}:
            profile['viaVoice'] = True
        if request.session_id:
            if request.workspace_root or request.permission_preset:
                raise ValueError('续聊不能替换会话工作区或隐式修改权限')
            return self.host.send_input(request.session_id, request.content,
                client_submit_id=submit_id, events=events, conversation=profile,
                attachments=list(request.attachments) or None)
        from personai.providers.reasoning import supports, validate_effort
        validate_effort(reasoning_effort)
        if reasoning_effort != 'default':
            from personai.providers.model_config import resolve_model_config, resolve_model_config_by_id
            target = self.host.get_agent_target(route.target_id) or {}
            provider_id = target.get('providerId')
            config = resolve_model_config_by_id(provider_id) if provider_id else resolve_model_config()
            if config is None or not supports(config.protocol, config.model, reasoning_effort):
                raise ValueError('当前模型不支持所选思考强度，请重新选择后发送')
        return self.host.start_agent(
            route.target_id, content=request.content, title=route.title, kind='chat',
            workspace_id=route.key.workspace_id, client_submit_id=submit_id, events=events,
            attachments=list(request.attachments) or None,
            harness_spec={'schemaVersion': 1, 'conversation': profile, 'reasoningEffort': reasoning_effort,
                **({'pauseOnToolBudget': True} if pause_on_tool_budget else {}),
                **({'goalRoundLimit': goal_round_limit} if goal_round_limit and route.key.channel == 'desktop' else {}),
                **({'filePolicy': {'root': request.workspace_root, 'preset': request.permission_preset or 'read-only'}}
                   if request.workspace_root or request.permission_preset else {})},
        )

    def start(self, content: str, *, channel: str, emotion_enabled: bool = False,
              title: str = '', workspace_id: str = '', client_submit_id: str = '',
              events: RuntimeEvents | None = None, workspace_root: str = '', permission_preset: str = '',
              attachments: list | None = None, pause_on_tool_budget: bool = False,
              goal_round_limit: int = 0, reasoning_effort: str = "default") -> dict:
        return self.dispatch(RouteRequest(content, channel=channel, workspace_id=workspace_id,
            title=title, client_submit_id=client_submit_id,
            presentation=ConversationPresentation(emotion_enabled), workspace_root=workspace_root,
            permission_preset=permission_preset, attachments=tuple(attachments or ())), events=events,
            pause_on_tool_budget=pause_on_tool_budget, goal_round_limit=goal_round_limit, reasoning_effort=reasoning_effort)

    def send(self, session_id: str, content: str, *, channel: str,
             workspace_id: str = '', emotion_enabled: bool = False, client_submit_id: str = '',
             events: RuntimeEvents | None = None, attachments: list | None = None) -> dict:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError('会话不存在')
        return self.dispatch(RouteRequest(content, channel=channel, workspace_id=workspace_id,
            session_id=session_id, client_submit_id=client_submit_id,
            presentation=ConversationPresentation(emotion_enabled),
            attachments=tuple(attachments or ())), events=events)
