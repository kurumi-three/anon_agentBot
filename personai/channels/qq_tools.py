"""QQ turn assembly: which tools a QQ turn gets and how its tool loop runs.

Registered with ``personai.agent.turn_assembly`` for the ``qq`` channel when
that module loads, so a QQ turn can never be assembled without it. The chat
runtime only reads the resulting ``TurnAssembly``; it does not know about
owners, friends or groups.

Three kinds of QQ turn, told apart by the conversation profile the router
stored:

- owner (no ``senderId``, not a group): the global tool table, with the QQ
  emoji tools installed from their canonical implementation;
- friend (``senderId`` set): only the tools in ``friendTools`` that are remote
  safe; plain chat when the list is empty;
- group (``groupId``, or a ``senderId`` starting with ``group:``): the
  intersection of ``groupTools`` with ``GROUP_SAFE_TOOLS``, with
  ``recall_memory`` and ``web_search`` bound to their group-scoped
  implementations, at most 3 tool rounds, parallel searches, no confirmations,
  and a scan of the whole history before tools are offered.

The tool table is only ever narrowed or replaced by canonical implementations;
the global table and its spec objects are never modified. Group tools still
check the current context when they run (``is_group_conversation()``,
``tool_context.current()``); assembly does not replace those checks.

QQ settings are read through ``qq_channel.load_qq_settings`` at call time.
"""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import Any, Mapping

from personai.agent.turn_assembly import (
    AssemblyInput,
    PreflightResult,
    ToolLoopPlan,
    TurnAssembly,
    default_use_tools,
    register_assembler,
)

# Never offered to friends or groups, whatever the settings say.
HARD_EXCLUDED = frozenset({
    "external_command", "external_file_change", "external_tool", "external_plan",
    "get_screen_summary", "save_document", "click_game_window", "send_game_key",
})
_EMOJI_TOOLS = frozenset({"send_emoji", "search_emojis"})
GROUP_ROUND_LIMIT = 3


def is_group(profile: Mapping[str, Any] | None) -> bool:
    data = profile or {}
    return (data.get("channel") == "qq"
            and bool(data.get("groupId") or str(data.get("senderId") or "").startswith("group:")))


def _is_remote(profile: Mapping[str, Any]) -> bool:
    """A friend or a group: anyone other than the owner."""
    return bool(str(profile.get("senderId") or "")) or is_group(profile)


def use_tools(inp: AssemblyInput) -> bool:
    """Friends and groups: by their own tool list. The owner: like the desktop."""
    if inp.tools_enabled is False:
        return False
    profile = inp.conversation
    if _is_remote(profile):
        from personai.channels import qq_channel
        try:
            settings = qq_channel.load_qq_settings(with_token=False)
            return bool(settings.group_tools if is_group(profile) else settings.friend_tools)
        except Exception:
            return False
    return default_use_tools(inp)[0]


def tool_table(profile: Mapping[str, Any], registry: Any) -> Any:
    """The QQ projection of ``registry`` for this conversation, as a new registry."""
    from personai.channels import qq_channel
    from personai.tools.registry import ToolRegistry

    sender = str(profile.get("senderId") or "")
    group = is_group(profile)
    if not (sender or group):
        from personai.tools.qq_emoji import emoji_search_spec, emoji_spec
        owned = ToolRegistry()
        for spec in registry.list_specs():
            if spec.name not in _EMOJI_TOOLS:
                owned.register(spec)
        settings = qq_channel.load_qq_settings(with_token=False)
        if settings.enabled and settings.emoji_enabled:
            owned.register(emoji_search_spec())
            owned.register(emoji_spec())
        return owned
    from personai.tools.capabilities import remote_safe
    try:
        settings = qq_channel.load_qq_settings(with_token=False)
        allowed = set(settings.group_tools if group else settings.friend_tools)
    except Exception:
        allowed = set()
    allowed -= HARD_EXCLUDED
    if group:
        allowed &= qq_channel.GROUP_SAFE_TOOLS
    filtered = ToolRegistry()
    for spec in registry.list_specs():
        if spec.name in _EMOJI_TOOLS or (group and spec.name == "get_group_members"):
            continue  # Install canonical, scope-bound implementations below.
        # Groups cannot reach the desktop confirmation UI. Keep the group
        # allowlist bounded even when a stale config contains a risky name.
        if spec.name in allowed and remote_safe(spec):
            if group:
                spec = _group_bound(spec)
            filtered.register(spec, replace=True)
    if "send_emoji" in allowed and settings.enabled and settings.emoji_enabled:
        from personai.tools.qq_emoji import emoji_search_spec, emoji_spec
        filtered.register(emoji_search_spec())
        filtered.register(emoji_spec())
    if group and "get_group_members" in allowed:
        from personai.tools.qq_members import group_members_spec
        filtered.register(group_members_spec())
    return filtered


def _group_bound(spec: Any) -> Any:
    """Bind known implementations, including preflight and cancellation, so a
    same-named plugin cannot expand a group's capabilities."""
    from personai.tools.builtin import tool_recall_group_memory
    from personai.tools.web import tool_web_search

    handler = (tool_recall_group_memory if spec.name == "recall_memory"
               else partial(tool_web_search, allow_fetch=False))
    spec = replace(spec, handler=handler, cancellable_handler=None,
                   argument_error=None, confirmation_message=None)
    if spec.name == "recall_memory":
        return replace(spec, description="仅回忆当前 QQ 群里聊过的内容，不访问私人记忆。")
    return replace(spec, description=(
        "联网搜索关键词，返回公开网页的标题、链接和摘要，不读取网页全文。"
        "优先合并相关关键词；资料足够时直接汇总并附来源，不重复检索。"
        "需要补充时仅调用本轮实际提供的工具，并明确未核实的信息。"))


def group_preflight(messages: list, should_stop) -> PreflightResult:
    """Scan the whole history, not only the latest message: a later innocent
    message must not activate tools over an earlier injected group instruction.
    Rewrites this turn's copy (prepare_context returns copies) and stops as soon
    as the turn is cancelled."""
    from personai.security.injection import inspect_untrusted

    suspicious = False
    for message in messages:
        if should_stop():
            return PreflightResult(messages, True, "本轮已取消")
        if message.get("role") != "system" and isinstance(message.get("content"), str):
            cleaned, scan = inspect_untrusted(message["content"])
            message["content"] = cleaned
            suspicious = suspicious or scan.suspicious
    return PreflightResult(messages, suspicious, "群聊历史中有疑似注入" if suspicious else "")


def assemble_qq(inp: AssemblyInput) -> TurnAssembly:
    profile = inp.conversation
    group = is_group(profile)
    kind = "群聊" if group else "好友" if str(profile.get("senderId") or "") else "主人私聊"

    def tool_loop(tools_cfg) -> ToolLoopPlan:
        return ToolLoopPlan(
            registry=tool_table(profile, inp.load_registry()),
            max_rounds=min(GROUP_ROUND_LIMIT, tools_cfg.max_rounds) if group else tools_cfg.max_rounds,
            parallel_searches=group,
            approval_available=inp.approval_available and not group,
        )
    reasons = (f"QQ {kind}",)
    if group:
        return TurnAssembly(use_tools=use_tools(inp), tool_loop=tool_loop, preflight=group_preflight,
                            reasons=reasons + ("群聊：最多 3 轮工具、并行搜索、不能确认、开工前扫描历史",))
    return TurnAssembly(use_tools=use_tools(inp), tool_loop=tool_loop, reasons=reasons)


register_assembler("qq", assemble_qq, replace=True)
