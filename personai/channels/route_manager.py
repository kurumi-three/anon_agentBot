"""Typed, local conversation routing; no execution, I/O or model inference.

Ingress authenticates the sender before constructing a route. A route key is
an address, not a credential. Host remains the only execution owner, and its
runtime resolves the configured model independently of the message channel.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import re
from types import MappingProxyType

from personai.prompts.assistant_identity import ASSISTANT_TARGET_ID


class SessionScopeMismatch(ValueError):
    """The saved session cannot be used by the authenticated channel scope."""


def scoped_conversation_profile(profile: Mapping | None, workspace_id: str) -> dict | None:
    """A persisted group scope always retains its restricted channel identity."""
    result = dict(profile) if isinstance(profile, Mapping) else None
    if workspace_id.startswith('qq:group:'):
        result = result or {}
        group = workspace_id.split(':')[-1]
        result.update(channel='qq', groupId=group, emotionEnabled=False)
        sender = str(result.get('senderId') or '')
        if not sender.startswith(f'group:{group}:'):
            result['senderId'] = f'group:{group}:unknown'
    return result


def _identifier(value: str, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string')
    if any(ord(char) < 32 for char in value):
        raise ValueError(f'{name} must not contain control characters')
    return value.strip()


@dataclass(frozen=True)
class RouteKey:
    channel: str
    workspace_id: str = ''

    def __post_init__(self) -> None:
        object.__setattr__(self, 'channel', _identifier(self.channel, 'channel'))
        object.__setattr__(self, 'workspace_id', _identifier(self.workspace_id, 'workspace_id'))


@dataclass(frozen=True)
class ConversationPresentation:
    """Output formatting only; it never grants a tool or selects a model."""

    emotion_enabled: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.emotion_enabled, bool):
            raise ValueError('emotion_enabled must be a boolean')


@dataclass(frozen=True)
class RouteRequest:
    content: str
    channel: str = 'desktop'
    workspace_id: str = ''
    session_id: str = ''
    title: str = ''
    client_submit_id: str = ''
    presentation: ConversationPresentation = field(default_factory=ConversationPresentation)
    workspace_root: str = ''
    permission_preset: str = ''
    # 发送方标识（QQ 好友白名单场景）：主人为空，好友为自己的 QQ 号。
    # 好友会话工具受限、记忆隔离都由这个字段驱动。
    sender_id: str = ''
    # Image references already admitted to the attachment store. Immutable so a
    # frozen request cannot be mutated after routing.
    attachments: tuple = ()
    via_voice: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.content, str) or (not self.content.strip() and not self.attachments):
            raise ValueError('Conversation content must be non-empty text')
        for name in ('channel', 'workspace_id', 'session_id', 'client_submit_id', 'workspace_root', 'permission_preset', 'sender_id'):
            object.__setattr__(self, name, _identifier(getattr(self, name), name))
        if not isinstance(self.via_voice, bool):
            raise ValueError('via_voice must be a boolean')
        if not isinstance(self.title, str):
            raise ValueError('title must be a string')
        if not isinstance(self.presentation, ConversationPresentation):
            raise ValueError('presentation must be ConversationPresentation')
        if not isinstance(self.attachments, tuple):
            object.__setattr__(self, 'attachments', tuple(self.attachments or ()))


@dataclass(frozen=True)
class ChannelPolicy:
    title_prefix: str
    desktop_delivery: bool = False
    supports_emotion: bool = False
    accepts_confirmation: bool = False


@dataclass(frozen=True)
class RouteDecision:
    key: RouteKey
    policy: ChannelPolicy
    title: str
    presentation: ConversationPresentation
    target_id: str = ASSISTANT_TARGET_ID
    sender_id: str = ''

    def conversation_profile(self) -> dict:
        """Serialize at the existing storage/runtime boundary."""
        return scoped_conversation_profile({'channel': self.key.channel, 'emotionEnabled': self.presentation.emotion_enabled,
                **({'senderId': self.sender_id} if self.sender_id else {})}, self.key.workspace_id)


class RouteManager:
    """Resolve supported channels and verify an existing session's ownership.

    All channels share the pet target. Unknown channels never fall back to the
    desktop. QQ scope must match exactly; there is no wildcard peer fallback.
    Adding a channel also requires its adapter, memory scope and policy tests.
    """

    _policies = MappingProxyType({
        'desktop': ChannelPolicy('', desktop_delivery=True,
                                 supports_emotion=True, accepts_confirmation=True),
        'pet': ChannelPolicy('桌宠闲聊', desktop_delivery=True,
                             supports_emotion=True, accepts_confirmation=True),
        'qq': ChannelPolicy('QQ 私聊'),
    })

    def policy(self, channel: str) -> ChannelPolicy:
        channel = _identifier(channel, 'channel')
        try:
            return self._policies[channel]
        except KeyError:
            raise ValueError('Unsupported conversation channel') from None

    def bind(self, channel: str, workspace_id: str = '') -> RouteKey:
        key = RouteKey(channel, workspace_id)
        self.policy(key.channel)
        if key.channel == 'qq':
            parts = key.workspace_id.split(':')
            valid_private = len(parts) == 3 and parts[0] == 'qq' and parts[1] != 'group' and all(parts[1:])
            valid_group = (len(parts) == 4 and parts[:2] == ['qq', 'group']
                           and all(re.fullmatch(r'[1-9][0-9]{4,19}', part) for part in parts[2:]))
            if (not (valid_private or valid_group)
                    or any(char.isspace() for char in key.workspace_id)):
                raise ValueError('QQ conversations require a verified bot/peer scope')
        return key

    def validate_session(self, key: RouteKey, session: Mapping, harness_spec: Mapping | None) -> None:
        self.bind(key.channel, key.workspace_id)
        profile = harness_spec.get('conversation') if isinstance(harness_spec, Mapping) else None
        if (not isinstance(profile, Mapping) or session.get('kind') != 'chat'
                or profile.get('channel') != key.channel
                or session.get('agent_target_id') != ASSISTANT_TARGET_ID):
            raise SessionScopeMismatch('会话不属于当前聊天渠道')
        if key.workspace_id and session.get('workspace_id') != key.workspace_id:
            raise SessionScopeMismatch('会话不属于当前渠道的用户或工作区')

    def resolve(self, request: RouteRequest, *, session: Mapping | None = None,
                harness_spec: Mapping | None = None) -> RouteDecision:
        if not isinstance(request, RouteRequest):
            raise TypeError('request must be RouteRequest')
        key = self.bind(request.channel, request.workspace_id)
        policy = self.policy(key.channel)
        if key.channel == 'qq' and key.workspace_id.startswith('qq:group:'):
            policy = ChannelPolicy('QQ 群聊')
        if request.session_id:
            if session is None or session.get('id') != request.session_id:
                raise ValueError('会话不存在')
            self.validate_session(key, session, harness_spec)
            # A desktop continuation stays in its saved workspace even if the
            # active desktop workspace changed after the conversation began.
            key = RouteKey(key.channel, session.get('workspace_id') or '')
        excerpt = request.content.strip()[:40]
        if policy.title_prefix:
            default_title = f"{policy.title_prefix} · {excerpt}" if excerpt else policy.title_prefix
        else:
            default_title = excerpt or '新对话'
        return RouteDecision(key=key, policy=policy,
            title=request.title or default_title,
            presentation=ConversationPresentation(
                policy.supports_emotion and request.presentation.emotion_enabled),
            sender_id=request.sender_id)
