"""QQ-only outbound policy; models never supply a recipient or filesystem path."""
from __future__ import annotations

import base64
import json
import re
import time

from personai.agent import sessions
from personai.channels.qq_channel import QQSettings
from personai.channels import qq_emoji


def destination(session_id: str, settings: QQSettings) -> tuple[str, str]:
    session = sessions.get_session(session_id) or {}
    spec = sessions.get_harness_spec(session_id) or {}
    if (spec.get('conversation') or {}).get('channel') != 'qq':
        raise ValueError('表情发送仅用于当前 QQ 会话。')
    scope = str(session.get('workspace_id') or '')
    match = re.fullmatch(r'qq:(group:)?([1-9][0-9]{4,19}):([1-9][0-9]{4,19})', scope)
    if not match:
        raise ValueError('QQ 会话归属无效。')
    group, bot, peer = match.groups()
    if not settings.enabled or not settings.emoji_enabled or settings.bot_id != bot:
        raise ValueError('QQ 表情发送未启用，或机器人账号已经变更。')
    if group:
        if peer not in settings.group_ids or 'send_emoji' not in settings.group_tools:
            raise ValueError('当前群没有开放表情发送。')
        peer = 'group:' + peer
    elif peer not in settings.allowed_peers or (peer != settings.owner_id and 'send_emoji' not in settings.friend_tools):
        raise ValueError('当前私聊没有开放表情发送。')
    return bot, peer


def prepare(row: dict, settings: QQSettings) -> list[dict]:
    if not row.get('expires') or row['expires'] <= time.time():
        raise ValueError('表情已过期。')
    try:
        payload = json.loads(row['payload'])
        sid, tid, asset_id = payload['sessionId'], payload['turnId'], payload['emojiId']
    except (ValueError, TypeError, KeyError):
        raise ValueError('表情发送记录无效。') from None
    if destination(sid, settings) != (row['bot'], row['peer']):
        raise ValueError('表情目标已变化。')
    turn = sessions.get_turn(tid) or {}
    if turn.get('session_id') != sid or turn.get('status') not in ('running', 'completed'):
        raise ValueError('表情所属回合已取消或失败。')
    data, _ = qq_emoji.read_image(asset_id, require_enabled=True)
    return [{'type': 'image', 'data': {'file': 'base64://' + base64.b64encode(data).decode('ascii')}}]
