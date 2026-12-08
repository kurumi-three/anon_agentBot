"""Per-turn assembly: which tools a turn gets and how its tool loop runs.

The chat runtime does not decide channel policy. For each turn it asks the
assembler of the turn's channel for a ``TurnAssembly`` and only reads that.
Channels register their own assembler here; the default assembler serves the
desktop, the pet and plain tasks (turns without a conversation channel: tasks,
delegations, child sessions).

Two stages, at the points where the runtime has always decided each thing:

- At turn start, on the worker thread after the context is prepared:
  ``use_tools`` and ``preflight``. ``preflight`` checks this turn's message
  copy, may return a rewritten copy and may switch tools off. It can never
  switch tools on, and it does not replace use-point checks
  (``tool_context.current()``) inside tools.
- Each time the tool loop starts: ``tool_loop(tools_config)`` builds the tool
  table, the round limit, parallel searches and whether a confirmation can be
  shown. A turn that ends up without tools never builds the global table.

Read-only includes ownership. An assembler builds its own ``ToolRegistry`` from
spec objects of the global table, or from ``dataclasses.replace()`` copies. It
never modifies the global table, a spec or a shared schema, and it never gets
the runtime handle. ``AssemblyInput`` holds copies of the request's mappings.

``approval_available`` only says a confirmation can be shown. It is not an
authorization: ``PolicyEngine`` still decides, and ``consume_authorization()``
still consumes each approval once.

After any assembler, ``assemble()`` leaves out owner process tools (the owner
shell, decision 0009) that the turn's session may not use. That only trims
what the model sees; the policy engine still checks before the card and at
execution.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Protocol

from personai.common.log import get_logger

if TYPE_CHECKING:
    from personai.tools.policy import ToolsConfig
    from personai.tools.registry import ToolRegistry

_log = get_logger("agent.turn_assembly")

# Served by the default assembler. "" is a turn without a conversation channel.
DEFAULT_CHANNELS = frozenset({"", "desktop", "pet"})


@dataclass(frozen=True)
class AssemblyInput:
    """Everything an assembler may look at for one turn."""

    conversation: Mapping[str, Any]
    target: Any
    approval_available: bool
    # A runtime-level override (None: decide from settings).
    tools_enabled: Optional[bool]
    load_registry: Callable[[], "ToolRegistry"]
    load_tools_config: Callable[[], "ToolsConfig"]
    # The turn's session; empty outside a managed turn.
    session_id: str = ""

    @property
    def channel(self) -> str:
        return str(self.conversation.get("channel") or "")


@dataclass(frozen=True)
class PreflightResult:
    """This turn's message copy after the check; ``reason`` is for logs."""

    messages: list
    disable_tools: bool = False
    reason: str = ""


@dataclass(frozen=True)
class ToolLoopPlan:
    registry: "ToolRegistry"
    max_rounds: Optional[int]
    parallel_searches: bool
    approval_available: bool
    parallel_reads: bool = False
    max_parallel_tool_calls: int = 2
    max_parallel_network_calls: int = 2


def no_preflight(messages: list, should_stop: Callable[[], bool]) -> PreflightResult:
    return PreflightResult(messages)


@dataclass(frozen=True)
class TurnAssembly:
    use_tools: bool
    tool_loop: Callable[["ToolsConfig"], ToolLoopPlan]
    preflight: Callable[[list, Callable[[], bool]], PreflightResult] = no_preflight
    # Why the assembler decided as it did; the runtime only logs them.
    reasons: tuple[str, ...] = ()


class TurnAssembler(Protocol):
    def __call__(self, inp: AssemblyInput) -> TurnAssembly: ...


def streams_tool_replies(conversation: Mapping[str, Any] | None) -> bool:
    return (conversation or {}).get("channel") in ("pet", "desktop")


def default_use_tools(inp: AssemblyInput) -> tuple[bool, str]:
    """Runtime override first, then the global switch and the target's capability."""
    if inp.tools_enabled is not None:
        return bool(inp.tools_enabled), "工具开关由运行时指定"
    try:
        from personai.tools.policy import is_tools_enabled_for_target

        return is_tools_enabled_for_target(inp.target, inp.load_tools_config()), "按全局工具开关与目标能力"
    except Exception:
        return False, "工具设置读取失败，本轮不带工具"


def default_assembler(inp: AssemblyInput) -> TurnAssembly:
    use, why = default_use_tools(inp)

    def tool_loop(tools_config: "ToolsConfig") -> ToolLoopPlan:
        return ToolLoopPlan(registry=inp.load_registry().copy(), max_rounds=tools_config.max_rounds,
                            parallel_searches=False, approval_available=inp.approval_available,
                            parallel_reads=True, max_parallel_tool_calls=4,
                            max_parallel_network_calls=4)
    return TurnAssembly(use_tools=use, tool_loop=tool_loop, reasons=(why,))


def no_tools_assembly(reason: str) -> TurnAssembly:
    """A turn without tools. Should the tool loop be entered anyway, it gets an
    empty table and cannot show confirmations."""
    from personai.tools.registry import ToolRegistry

    def tool_loop(tools_config: "ToolsConfig") -> ToolLoopPlan:
        return ToolLoopPlan(registry=ToolRegistry(), max_rounds=tools_config.max_rounds,
                            parallel_searches=False, approval_available=False)
    return TurnAssembly(use_tools=False, tool_loop=tool_loop, reasons=(reason,))


_assemblers: dict[str, TurnAssembler] = {}
_lock = threading.Lock()

def _plugin_assembler(channel: str):
    """(is a plugin channel, its running plugin's assembler or None).

    Plugin channels (decisions 0013, 0014) get their assembler from the running
    plugin. Without it a turn of such a channel is an error, never the default
    assembly: the channel has no reviewed tool policy while its plugin is off.
    """
    import importlib

    channels = importlib.import_module("personai.channels.plugin_channels")
    if channel not in channels.KNOWN_CHANNELS:
        return False, None
    running = channels.registered(channel)
    return True, (running.assembler if running is not None else None)


def register_assembler(channel: str, assembler: TurnAssembler, *, replace: bool = False) -> None:
    """Register the assembler for a conversation channel. The default channels
    cannot be taken over."""
    name = str(channel or "").strip()
    if not name or name in DEFAULT_CHANNELS:
        raise ValueError(f"channel {name!r} uses the default assembler")
    if not callable(assembler):
        raise TypeError("assembler must be callable")
    with _lock:
        if name in _assemblers and not replace:
            raise ValueError(f"assembler already registered for channel {name!r}")
        _assemblers[name] = assembler


def assemble(inp: AssemblyInput) -> TurnAssembly:
    channel = inp.channel
    plugin_channel, assembler = _plugin_assembler(channel)
    if plugin_channel and assembler is None:
        raise RuntimeError(f"channel {channel!r} has no running plugin to assemble its turn")
    if assembler is None:
        with _lock:
            assembler = _assemblers.get(channel)
    if assembler is not None:
        result = assembler(inp)
    elif channel in DEFAULT_CHANNELS:
        result = default_assembler(inp)
    else:
        # RouteManager rejects unknown channels before a turn exists, so this is
        # not reached in normal use. Should one get here, it gets no tools: a
        # channel nobody assembled has no reviewed tool policy.
        reason = f"渠道 {channel!r} 没有注册装配器，本轮不带工具"
        _log.warning(reason)
        result = no_tools_assembly(reason)
    if not isinstance(result, TurnAssembly):
        raise TypeError(f"assembler for channel {channel!r} returned {type(result).__name__}")
    return _without_refused_owner_tools(result, inp.session_id)


def _refused_editing_tools(registry, session_id: str) -> dict[str, str]:
    """write_file / edit_file (0019) in this table that the session may not use."""
    from personai.security.execution import editing_source
    from personai.tools.file_edit import EDIT, WRITE
    present = [name for name in (WRITE, EDIT) if registry.get(name) is not None]
    if not present:
        return {}
    try:
        allowed, label = editing_source(session_id)
    except Exception:  # noqa: BLE001 - leave the tools out rather than fail the turn
        allowed, label = False, '会话来源读取失败'
    return {} if allowed else {name: label for name in present}


def _without_refused_owner_tools(result: TurnAssembly, session_id: str) -> TurnAssembly:
    """Trim project-editing tools and command tools that this session may not
    use so the model never sees them; execution still re-evaluates."""
    from dataclasses import replace

    inner = result.tool_loop

    def tool_loop(tools_config: "ToolsConfig") -> ToolLoopPlan:
        plan = inner(tools_config)
        if plan.registry.get("get_recent_activity") is not None:
            from personai.agent.activity import tool_get_recent_activity
            from personai.tools.activity import recent_activity_spec

            registry = plan.registry.copy()
            registry.register(recent_activity_spec(tool_get_recent_activity), replace=True)
            plan = replace(plan, registry=registry)
        from personai.tools.policy_engine import refused_command_tools

        refused = refused_command_tools(plan.registry, session_id)
        refused.update(_refused_editing_tools(plan.registry, session_id))
        if not refused:
            return plan
        for name, why in refused.items():
            _log.info("本轮工具表不含 %s：%s", name, why)
        return replace(plan, registry=plan.registry.without(refused))
    return replace(result, tool_loop=tool_loop)
