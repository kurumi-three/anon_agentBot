"""Group-scoped social impression & slang learning tools for QQ conversations."""
from __future__ import annotations

import json
import re
from typing import Any

from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec

_GROUP_WS_RE = re.compile(r"qq:group:([1-9][0-9]{4,19}):([1-9][0-9]{4,19})")


def _resolve_group_scope(raw_group_id: str = "") -> tuple[str, str, str]:
    """Resolve (bot_id, group_id, owner_id) for current QQ group or authorized owner session."""
    from personai.agent import sessions, tool_context
    from .channel import load_qq_settings, qq_id
    from .group_history import _is_owner_or_local_session

    sid, _ = tool_context.current()
    settings = load_qq_settings(with_token=False)
    if not settings.enabled:
        raise ValueError("QQ 接入未启用")
    session = sessions.get_session(sid) or {}
    ws = str(session.get("workspace_id") or "")
    match = _GROUP_WS_RE.fullmatch(ws)
    if match:
        bot_id, group_id = match.groups()
        if bot_id != settings.bot_id or group_id not in settings.group_ids:
            raise ValueError("当前群未授权使用印象与黑话档案")
        if raw_group_id and qq_id(raw_group_id) != group_id:
            raise ValueError("群聊中仅可读写本群的印象与黑话档案")
        return bot_id, group_id, settings.owner_id
    if not _is_owner_or_local_session(sid):
        raise ValueError("仅可在白名单 QQ 群聊或主人会话中使用此工具")
    gid = qq_id(raw_group_id) if raw_group_id else (settings.group_ids[0] if len(settings.group_ids) == 1 else "")
    if not gid or gid not in settings.group_ids:
        raise ValueError("请指定一个在后台白名单中的群号 group_id")
    return settings.bot_id, gid, settings.owner_id


def _social_store():
    from .channel import QQStore
    from .social_memory import GroupSocialStore

    return GroupSocialStore(QQStore())


def tool_update_member_impression(args: dict[str, Any]) -> ToolResult:
    from .channel import qq_id

    try:
        if not isinstance(args, dict) or set(args) - {"user_id", "delta", "tags", "note", "display_name", "group_id"}:
            raise ValueError("参数仅支持 user_id、delta(-10..10)、tags、note、display_name 及可选 group_id")
        uid = qq_id(args.get("user_id"))
        if not uid:
            raise ValueError("请提供有效的群友 QQ 号 user_id")
        delta = args.get("delta", 0)
        if type(delta) is not int or not -10 <= delta <= 10:
            raise ValueError("delta 必须为 -10 到 10 之间的整数")
        tags = args.get("tags")
        if tags is not None and (not isinstance(tags, list) or len(tags) > 8 or any(not isinstance(t, str) for t in tags)):
            raise ValueError("tags 必须为不超过 8 个字符串的列表")
        note = args.get("note")
        if note is not None and not isinstance(note, str):
            raise ValueError("note 必须为字符串")
        display_name = str(args.get("display_name") or "")
        bot_id, group_id, owner_id = _resolve_group_scope(str(args.get("group_id") or ""))
        if uid == bot_id:
            raise ValueError("不能给自己建群友印象卡")
        saved = _social_store().update_member(
            bot_id,
            group_id,
            uid,
            delta=delta,
            tags=tags,
            note=note,
            display_name=display_name,
            is_owner=(uid == owner_id),
        )
        return ToolResult(True, json.dumps({"ok": True, "groupId": group_id, "member": saved}, ensure_ascii=False))
    except ValueError as exc:
        return ToolResult(False, "", str(exc))
    except Exception:
        return ToolResult(False, "", "更新群友印象档案失败，请稍后再试。")


def tool_learn_group_slang(args: dict[str, Any]) -> ToolResult:
    try:
        if not isinstance(args, dict) or set(args) - {"term", "meaning", "example", "group_id"}:
            raise ValueError("参数仅支持 term、meaning、可选 example 和 group_id")
        term = str(args.get("term") or "").strip()
        meaning = str(args.get("meaning") or "").strip()
        example = str(args.get("example") or "").strip()
        if not term or len(term) > 24 or not meaning or len(meaning) > 120:
            raise ValueError("term（1-24字）和 meaning（1-120字）为必填项")
        bot_id, group_id, _ = _resolve_group_scope(str(args.get("group_id") or ""))
        saved = _social_store().learn_slang(bot_id, group_id, term, meaning, example=example)
        return ToolResult(True, json.dumps({"ok": True, "slang": saved}, ensure_ascii=False))
    except ValueError as exc:
        return ToolResult(False, "", str(exc))
    except Exception:
        return ToolResult(False, "", "记录群黑话词条失败，请稍后再试。")


def tool_get_group_social_profile(args: dict[str, Any]) -> ToolResult:
    from personai.agent import tool_context
    from .channel import qq_id
    from .group_history import current_history_source

    try:
        if not isinstance(args, dict) or set(args) - {"user_id", "group_id", "refresh"}:
            raise ValueError("参数仅支持可选 user_id、group_id 和 refresh")
        refresh = args.get("refresh", False)
        if type(refresh) is not bool:
            raise ValueError("refresh 必须为布尔值")
        bot_id, group_id, owner_id = _resolve_group_scope(str(args.get("group_id") or ""))
        store = _social_store()
        group_profile = store.get_group_profile(bot_id, group_id)
        if refresh or group_profile is None:
            source = current_history_source(bot_id)
            if source is not None and group_id in source.allowed_groups:
                ctx = tool_context.optional_current()
                try:
                    refreshed = source.refresh_group_profile(
                        group_id, store, force=refresh, should_stop=ctx[2],
                    )
                    if refreshed is not None:
                        group_profile = refreshed
                except Exception:  # noqa: BLE001
                    pass
        raw_uid = str(args.get("user_id") or "").strip()
        if raw_uid:
            uid = qq_id(raw_uid)
            if not uid:
                raise ValueError("user_id 不是有效的 QQ 号")
            member = store.get_member(bot_id, group_id, uid, is_owner=(uid == owner_id))
            payload = {
                "groupId": group_id,
                "groupProfile": group_profile,
                "member": member,
                "slang": store.list_slang(bot_id, group_id, limit=15),
            }
        else:
            payload = {
                "groupId": group_id,
                "groupProfile": group_profile,
                "members": store.list_members(bot_id, group_id, owner_id=owner_id, limit=15),
                "slang": store.list_slang(bot_id, group_id, limit=20),
            }
        return ToolResult(True, json.dumps(payload, ensure_ascii=False))
    except ValueError as exc:
        return ToolResult(False, "", str(exc))
    except Exception:
        return ToolResult(False, "", "读取本群画像与印象档案失败。")


def update_member_impression_spec() -> ToolSpec:
    return ToolSpec(
        capabilities=ToolCapabilities(data=("qq.send",)),
        name="update_member_impression",
        description=(
            "记录或微调对本群某位群友的印象标签、熟络度好感变化（单次 -10～+10）和性格备注。"
            "适合在互动中发现对方鲜明特点（如热心帮人、爱发猫图、夜猫子、爱杠嘴）时顺手记下，方便以后聊天更有熟人感。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "群友 QQ 号"},
                "delta": {
                    "type": "integer",
                    "minimum": -10,
                    "maximum": 10,
                    "description": "熟络/好感变化值（友善有趣 +2～+6，杠精冒犯 -2～-8，仅改标签可传 0）",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 8,
                    "description": "追加的简短印象标签，如 ['二次元', '夜猫子']",
                },
                "note": {"type": "string", "description": "不超过 160 字的印象小结"},
                "display_name": {"type": "string", "description": "可选，对方最新常用昵称或群名片"},
                "group_id": {"type": "string", "description": "可选，仅主人跨群维护时填写"},
            },
            "required": ["user_id"],
            "additionalProperties": False,
        },
        handler=tool_update_member_impression,
    )


def learn_group_slang_spec() -> ToolSpec:
    return ToolSpec(
        capabilities=ToolCapabilities(data=("qq.send",)),
        name="learn_group_slang",
        description=(
            "学习并沉淀本群高频出现的内部梗、黑话或专属称呼（仅对本群生效）。"
            "当你从群聊上下文里听懂了一个本群特有梗或群友教了你一个群黑话时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "term": {"type": "string", "description": "黑话/梗词条（1～24 字）"},
                "meaning": {"type": "string", "description": "该词在本群里的真实含义或用法（1～120 字）"},
                "example": {"type": "string", "description": "可选，一句群内使用例句"},
                "group_id": {"type": "string", "description": "可选，仅主人跨群维护时填写"},
            },
            "required": ["term", "meaning"],
            "additionalProperties": False,
        },
        handler=tool_learn_group_slang,
    )


def get_group_social_profile_spec() -> ToolSpec:
    return ToolSpec(
        capabilities=ToolCapabilities(data=("qq.read",)),
        name="get_group_social_profile",
        description=(
            "查询本群（或主人指定的白名单群）根据群名与群公告分析出的群类型/群规画像、"
            "已记住的群友印象档案、熟络度以及学过的群黑话词典；传 refresh=true 可实时重拉群信息与群公告重新分析。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "可选，查指定群友 QQ 号；留空返回群画像、活跃群友与黑话列表"},
                "group_id": {"type": "string", "description": "可选，仅主人私聊或电脑端查询指定白名单群时填写"},
                "refresh": {"type": "boolean", "description": "可选，设为 true 时立刻重新拉取群名与群公告更新群画像"},
            },
            "additionalProperties": False,
        },
        handler=tool_get_group_social_profile,
    )
