"""QQ turn assembly: which tools a QQ turn gets and how its tool loop runs.

Registered with ``personai.agent.turn_assembly`` for the ``qq`` channel when
that module loads, so a QQ turn can never be assembled without it. The chat
runtime only reads the resulting ``TurnAssembly``; it does not know about
owners, friends or groups.

Three kinds of QQ turn, told apart by the conversation profile the router
stored:

- owner (no ``senderId``, not a group): a fixed allowlist (decision 0010):
  emoji tools, the owner's own memory, public web search when it is switched
  on, and system status. New global tools never join it automatically;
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

At execution, independently of the table: the policy engine asks
``refuse_local_capability`` (registered as the qq plugin channel, see
``channels.plugin_channels``) for every call in a QQ session, so a file,
process, desktop or screen-reading tool is refused in any QQ session even if a
table were built wrong. It can only add a refusal. Should the QQ code be
absent, every tool call of a QQ session is refused instead (decision 0013).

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
)

# Never offered to friends or groups, whatever the settings say.
HARD_EXCLUDED = frozenset({
    "external_command", "external_file_change", "external_tool", "external_plan",
    "get_screen_summary", "save_document", "click_game_window", "send_game_key",
})
_EMOJI_TOOLS = frozenset({"send_emoji", "search_emojis"})
GROUP_ROUND_LIMIT = 3

# The owner's QQ chat (decision 0010). The owner's identity decides whose memory
# it is; the channel decides what may be done, and a QQ message is remote. Fixed
# in code: a tool joins only by changing this set and the decision record.
OWNER_TOOLS = frozenset({"recall_memory", "save_memory", "web_search", "get_system_status"})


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


def tool_table(profile: Mapping[str, Any], registry: Any, *, owner_full: bool = False) -> Any:
    """The QQ projection of ``registry`` for this conversation, as a new registry."""
    from personai.channels import qq_channel
    from personai.tools.registry import ToolRegistry

    sender = str(profile.get("senderId") or "")
    group = is_group(profile)
    if not (sender or group):
        # Decision 0012: in the full tier the owner's private chat gets the
        # desktop pet's table; owner_full is decided by the caller from host
        # records (qq_owner_access.full_owner_session), never from the profile.
        return registry.copy() if owner_full else _owner_table(registry)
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


def _owner_table(registry: Any) -> Any:
    """The owner's allowlist, built from the built-in tool definitions.

    The global table only says which listed tools exist this turn (web_search
    only while web access is on). Each one is then taken from its built-in
    definition, not from the global table, so a same-named plugin can replace
    neither the handler nor the description, schema or declared capability. A
    second layer refuses anything that declares file, process or desktop
    capability, should the list ever name one by mistake.
    """
    from personai.channels import qq_channel
    from personai.tools.registry import ToolRegistry

    present = {spec.name for spec in registry.list_specs()} & OWNER_TOOLS
    owned = ToolRegistry()
    for name in sorted(present):
        spec = _owner_builtin(name)
        if spec is None or _local_capability(spec):
            continue
        owned.register(spec)
    settings = qq_channel.load_qq_settings(with_token=False)
    if settings.enabled and settings.emoji_enabled:
        from personai.tools.qq_emoji import emoji_search_spec, emoji_spec
        owned.register(emoji_search_spec())
        owned.register(emoji_spec())
    return owned


def _owner_builtin(name: str) -> Any:
    """The built-in definition of a listed tool, or None when there is none."""
    from personai.tools.builtin import register_builtin_tools
    from personai.tools.registry import ToolRegistry

    if name == "web_search":
        from personai.tools.web import tool_web_search, web_search_spec

        # web_fetch is not offered; do not tell the model it can read pages.
        return replace(web_search_spec(), handler=partial(tool_web_search, allow_fetch=False), description=(
            "联网搜索关键词，返回公开网页的标题、链接和摘要，不读取网页全文。"
            "适合回答需要新信息或你不确定的问题；资料足够时直接汇总并附来源。"))
    builtins = ToolRegistry()
    register_builtin_tools(builtins)
    return builtins.get(name)


def _local_capability(spec: Any) -> bool:
    """File, process or desktop capability: never offered over QQ."""
    from personai.tools.capabilities import file_tool

    caps = spec.capabilities
    return caps is None or file_tool(spec) or caps.process or caps.desktop


def qq_session(session_id: str) -> bool:
    """A QQ session by the host's own records: the stored workspace or the
    conversation channel saved when the session was created."""
    from personai.agent import sessions

    session = sessions.get_session(str(session_id or "")) if session_id else None
    if not session:
        return False
    if str(session.get("workspace_id") or "").startswith("qq:"):
        return True
    spec = sessions.get_harness_spec(session["id"]) or {}
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    return isinstance(conversation, dict) and conversation.get("channel") == "qq"


def _reads_this_computer(spec: Any) -> bool:
    """File, process or desktop capability, or reading the screen or the code
    watcher (``perception.read``, which ``get_screen_summary`` declares without
    any desktop flag). Decision 0010 keeps all of these off QQ."""
    caps = spec.capabilities
    return _local_capability(spec) or "perception.read" in caps.data


def refuse_local_capability(session_id: str, spec: Any) -> str:
    """Execution-time check for QQ sessions, independent of the turn's tool
    table: a file, process, desktop or screen-reading tool is refused in any QQ
    conversation (owner, friend or group), even if a table were built wrong.
    Returns the reason, or "" to add no refusal. Never allows anything: the
    policy engine still decides everything else."""
    if spec is None or not qq_session(session_id) or not _reads_this_computer(spec):
        return ""
    import importlib
    if importlib.import_module("personai.channels.qq_owner_access").full_owner_session(session_id):
        return ""  # decision 0012: the owner's private chat in the full tier
    return "QQ 会话不能读取这台电脑的文件、屏幕，也不能运行程序或操作桌面；请在电脑上的桌宠里做。操作没有执行"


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
    import importlib
    access = importlib.import_module("personai.channels.qq_owner_access")
    owner_full = not group and not str(profile.get("senderId") or "") and access.full_owner_session(inp.session_id)

    def tool_loop(tools_cfg) -> ToolLoopPlan:
        return ToolLoopPlan(
            registry=tool_table(profile, inp.load_registry(), owner_full=owner_full),
            max_rounds=min(GROUP_ROUND_LIMIT, tools_cfg.max_rounds) if group else tools_cfg.max_rounds,
            parallel_searches=group,
            approval_available=inp.approval_available and not group,
        )
    reasons = (f"QQ {kind}" + ("（完整权限档）" if owner_full else ""),)
    if owner_full:
        return TurnAssembly(use_tools=default_use_tools(inp)[0], tool_loop=tool_loop, reasons=reasons)
    if group:
        return TurnAssembly(use_tools=use_tools(inp), tool_loop=tool_loop, preflight=group_preflight,
                            reasons=reasons + ("群聊：最多 3 轮工具、并行搜索、不能确认、开工前扫描历史",))
    return TurnAssembly(use_tools=use_tools(inp), tool_loop=tool_loop, reasons=reasons)


def _owner_full(session_id: str) -> bool:
    import importlib
    return importlib.import_module("personai.channels.qq_owner_access").full_owner_session(session_id)


def plugin_channel():
    """The channel rules the QQ plugin registers while it runs (decision 0013).
    While it is not running, every tool call in a QQ session is refused and
    QQ sessions cannot answer confirmations."""
    from personai.channels.plugin_channels import PluginChannel
    return PluginChannel("qq", refuse=refuse_local_capability, owner_full=_owner_full, assembler=assemble_qq,
                         friend_tools=_friend_tools)


def _friend_tools() -> tuple:
    from personai.channels import qq_channel
    return tuple(qq_channel.load_qq_settings().friend_tools)
