"""OneBot v11 notice event parsing (poke, recall, group join)."""
from __future__ import annotations

from dataclasses import dataclass
import time

from .channel import QQSettings, qq_id


@dataclass(frozen=True)
class PokeNotice:
    bot_id: str
    peer_id: str
    sender_id: str
    group_id: str = ""
    timestamp: float = 0.0

    @property
    def is_group(self) -> bool:
        return bool(self.group_id)


@dataclass(frozen=True)
class RecallNotice:
    bot_id: str
    peer_id: str
    user_id: str
    operator_id: str
    message_id: str
    group_id: str = ""
    timestamp: float = 0.0

    @property
    def is_group(self) -> bool:
        return bool(self.group_id)


@dataclass(frozen=True)
class GroupJoinNotice:
    bot_id: str
    peer_id: str
    group_id: str
    user_id: str
    timestamp: float = 0.0


@dataclass(frozen=True)
class GroupBanNotice:
    bot_id: str
    peer_id: str
    group_id: str
    sub_type: str  # "ban" | "lift_ban"
    duration: int  # seconds; 0 on lift_ban or whole-group ban
    operator_id: str = ""
    whole_group: bool = False
    timestamp: float = 0.0


def _valid_timestamp(event: dict) -> float:
    stamp = event.get("time")
    now = time.time()
    if isinstance(stamp, (int, float)) and now - 86400 <= stamp <= now + 300:
        return float(stamp)
    return now


def parse_poke_notice(event: object, settings: QQSettings) -> PokeNotice | None:
    """Parse OneBot v11 poke notice aimed directly at the bot."""
    if not isinstance(event, dict) or event.get("post_type") != "notice":
        return None
    if event.get("notice_type") != "notify" or event.get("sub_type") != "poke":
        return None
    bot = qq_id(event.get("self_id"))
    target = qq_id(event.get("target_id"))
    sender = qq_id(event.get("user_id"))
    if not bot or bot != settings.bot_id or target != bot or not sender or sender == bot:
        return None
    group = qq_id(event.get("group_id"))
    if group:
        if group not in settings.group_ids:
            return None
        return PokeNotice(bot, f"group:{group}", sender, group, _valid_timestamp(event))
    if sender not in settings.allowed_peers:
        return None
    return PokeNotice(bot, sender, sender, "", _valid_timestamp(event))


def parse_recall_notice(event: object, settings: QQSettings) -> RecallNotice | None:
    """Parse OneBot v11 group_recall or friend_recall notice (excluding bot self-recalls)."""
    if not isinstance(event, dict) or event.get("post_type") != "notice":
        return None
    notice_type = str(event.get("notice_type") or "")
    if notice_type not in ("group_recall", "friend_recall"):
        return None
    bot = qq_id(event.get("self_id"))
    user = qq_id(event.get("user_id"))
    message_id = str(event.get("message_id") or "").strip()
    if not bot or bot != settings.bot_id or not user or user == bot or not message_id:
        return None
    if notice_type == "group_recall":
        group = qq_id(event.get("group_id"))
        operator = qq_id(event.get("operator_id")) or user
        if not group or group not in settings.group_ids:
            return None
        return RecallNotice(bot, f"group:{group}", user, operator, message_id, group, _valid_timestamp(event))
    if user not in settings.allowed_peers:
        return None
    return RecallNotice(bot, user, user, user, message_id, "", _valid_timestamp(event))


def parse_group_join_notice(event: object, settings: QQSettings) -> GroupJoinNotice | None:
    """Parse OneBot v11 group_increase notice for an approved group."""
    if not isinstance(event, dict) or event.get("post_type") != "notice":
        return None
    if event.get("notice_type") != "group_increase":
        return None
    bot = qq_id(event.get("self_id"))
    group = qq_id(event.get("group_id"))
    user = qq_id(event.get("user_id"))
    if not bot or bot != settings.bot_id or not group or group not in settings.group_ids:
        return None
    if not user or user == bot:
        return None
    return GroupJoinNotice(bot, f"group:{group}", group, user, _valid_timestamp(event))


def parse_bot_group_join_notice(event: object, settings: QQSettings) -> GroupJoinNotice | None:
    """Parse OneBot v11 group_increase notice when the bot itself joins an approved group."""
    if not isinstance(event, dict) or event.get("post_type") != "notice":
        return None
    if event.get("notice_type") != "group_increase":
        return None
    bot = qq_id(event.get("self_id"))
    group = qq_id(event.get("group_id"))
    user = qq_id(event.get("user_id"))
    if not bot or bot != settings.bot_id or not group or group not in settings.group_ids:
        return None
    if user != bot:
        return None
    return GroupJoinNotice(bot, f"group:{group}", group, user, _valid_timestamp(event))


def parse_group_ban_notice(event: object, settings: QQSettings) -> GroupBanNotice | None:
    """Parse OneBot v11 group_ban notice affecting the bot itself or the whole group."""
    if not isinstance(event, dict) or event.get("post_type") != "notice":
        return None
    if event.get("notice_type") != "group_ban":
        return None
    sub_type = str(event.get("sub_type") or "").strip().lower()
    if sub_type not in ("ban", "lift_ban"):
        return None
    bot = qq_id(event.get("self_id"))
    group = qq_id(event.get("group_id"))
    if not bot or bot != settings.bot_id or not group or group not in settings.group_ids:
        return None
    raw_user = str(event.get("user_id") if event.get("user_id") is not None else "").strip()
    whole_group = raw_user == "0"
    if not whole_group and qq_id(raw_user) != bot:
        return None
    try:
        duration = max(0, int(event.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    operator = qq_id(event.get("operator_id"))
    return GroupBanNotice(
        bot_id=bot,
        peer_id=f"group:{group}",
        group_id=group,
        sub_type=sub_type,
        duration=duration,
        operator_id=operator,
        whole_group=whole_group,
        timestamp=_valid_timestamp(event),
    )
