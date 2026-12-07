"""Host-owned tool decisions; execution backends still enforce resource access.

Evaluation does not ask users, execute handlers, or grant permissions. File
escalation is an ASK handled by the tool-loop host; direct callers still fail
closed. Legacy denial records remain only for the compatibility retry path.
Registry execution evaluates again and checks the approval against the final
operation.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable
from enum import Enum
import hashlib
import json
from pathlib import Path
import weakref

from .capabilities import ToolCapabilities, file_tool
from .types import ToolCall, ToolResult, ToolSpec


class PermissionOutcome(str, Enum):
    ALLOW = 'allow'
    ASK = 'ask'
    DENY = 'deny'


@dataclass(frozen=True)
class ResourceAccess:
    path: str
    access: str


def operation_fingerprint(call: ToolCall) -> str:
    """Include every argument, including legacy permission protocol fields."""
    data = json.dumps({'name': call.name, 'arguments': call.arguments},
                      sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class PermissionDecision:
    outcome: PermissionOutcome
    code: str
    message: str = ''
    call_id: str = ''
    fingerprint: str = ''
    scope: tuple[str, str] = ()
    policy_revision: int | None = None
    policy_root: str = ''
    policy_mode: str = ''
    approval_policy: str = 'ask'
    resources: tuple[ResourceAccess, ...] = ()
    required_mode: str = ''
    strong_confirm: bool = False
    tainted: bool = False
    rule_directory: str = ''
    remembered_rule: tuple[int, int, str] | None = None

    def rejection(self, call: ToolCall) -> ToolResult:
        """Fail closed outside the host loop; retain the legacy retry credential."""
        from .file_sandbox import failure, record_denial
        if self.required_mode:
            record_denial(call, self.required_mode)
        if self.outcome == PermissionOutcome.ASK:
            if self.required_mode:
                return failure(call, self.message +
                               ' 当前调用入口没有宿主审批，操作未执行；修改参数或重复调用不能代替审批。',
                               'denial')
            return ToolResult(False, '', '此工具需要经过运行时确认，直接执行不可绕过审批',
                              name=call.name, call_id=call.id)
        return failure(call, self.message, self.code)

    def authorization_key(self) -> tuple:
        return (*self.operation_key(), self.policy_mode, self.approval_policy, self.outcome,
                self.code, self.strong_confirm, self.tainted)

    def operation_key(self) -> tuple:
        return (self.call_id, self.fingerprint, self.scope, self.policy_revision, self.policy_root, self.resources)


class PolicyEngine:
    """Decide for an already-discovered tool; never widen a registry or channel."""

    def evaluate(self, call: ToolCall, spec: ToolSpec | None) -> PermissionDecision:
        from personai.agent.tool_context import optional_current, current, current_delegation
        from .file_sandbox import current_policy, is_escalated
        from .approval import availability, UNAVAILABLE, saved_rule_authorization
        from personai.security.injection import should_escalate, escalation_reason

        decision = PermissionDecision(PermissionOutcome.ALLOW, 'allowed', call_id=call.id)
        if spec is None:
            return replace(decision, outcome=PermissionOutcome.DENY,
                           code='unknown-tool', message='unknown tool: ' + call.name)
        if not isinstance(spec.capabilities, ToolCapabilities):
            return replace(decision, outcome=PermissionOutcome.DENY,
                           code='undeclared-capability', message='工具未声明能力，操作没有执行')
        import importlib
        # By name: the registry imports this engine, a static edge back would
        # join both into the large import cycle (tools/check.py).
        owner, contributing = importlib.import_module('personai.tools.registry').contributed_owner(spec)
        if not contributing:
            # Decision 0013: a turn may still hold a tool whose plugin stopped.
            return replace(decision, outcome=PermissionOutcome.DENY, code='plugin-stopped',
                           message=f'提供这个工具的插件（{owner}）已停用，操作没有执行')
        refusal = _channel_refusal(spec)
        if refusal:
            return replace(decision, outcome=PermissionOutcome.DENY, code='channel-refusal', message=refusal)
        try:
            grant = current_delegation()
            if grant is not None:
                refusal = grant.refusal(call, spec, self.evaluate)
                if refusal:
                    return replace(decision, outcome=PermissionOutcome.DENY, code='delegation-limit', message=refusal)
            decision = replace(decision, fingerprint=operation_fingerprint(call))
            spec.capabilities.validate()
            if optional_current() is not None:
                decision = replace(decision, scope=current())
            policy = None
            needs_world = file_tool(spec) or spec.capabilities.network or spec.capabilities.process
            if needs_world:
                policy = current_policy()
            else:
                # Legacy sessions may still run pure/scoped-store tools. Their
                # handlers own data-scope checks, independently of filesystem mode.
                try:
                    policy = current_policy()
                except (ValueError, OSError):
                    pass
            if policy is not None:
                decision = replace(decision, policy_revision=policy['revision'],
                    policy_root=policy['root'], policy_mode=policy['mode'],
                    approval_policy=policy['approval'])
            decision = self._resources(call, spec, decision, policy)
            if decision.outcome == PermissionOutcome.DENY:
                return decision
            caps = spec.capabilities
            tainted = should_escalate(call.name)
            decision = self._approval_rule(call, spec, decision, tainted) if not owner else decision
            bound_rule = saved_rule_authorization()
            if bound_rule is not None and (
                not decision.remembered_rule or decision.remembered_rule != bound_rule.remembered_rule
                or decision.remembered_rule[2] != 'allow' or tainted
                or decision.operation_key() != bound_rule.operation_key()
            ):
                return replace(decision, outcome=PermissionOutcome.DENY, code='approval-rule-changed',
                               message='授权规则或文件操作已变化，操作没有执行')
            if decision.outcome == PermissionOutcome.DENY:
                return decision
            standing_file_permission = policy is not None and file_tool(spec) and not (
                caps.data or caps.network or caps.desktop or caps.process)
            decision = replace(decision, tainted=tainted)
            if decision.required_mode:
                return replace(decision, code='untrusted-content', message=escalation_reason()) if tainted else decision
            rule_asks = decision.remembered_rule is not None and decision.remembered_rule[2] == 'ask'
            needs_approval = not is_escalated() and (
                ((spec.requires_confirmation or spec.strong_confirmation) and not standing_file_permission)
                or decision.code == 'command-confirmation' or tainted or rule_asks)
            if not needs_approval:
                return decision
            decision = replace(decision, strong_confirm=bool(spec.strong_confirmation or tainted))
            if decision.approval_policy == 'never':
                return replace(decision, outcome=PermissionOutcome.DENY, code='approval-disabled',
                               message='本会话策略禁止请求授权；操作没有执行')
            if availability() == 'unavailable':
                return replace(decision, outcome=PermissionOutcome.DENY, code='approval-unavailable',
                               message=UNAVAILABLE)
            return replace(decision, outcome=PermissionOutcome.ASK,
                           code='untrusted-content' if tainted else 'tool-confirmation',
                           message=escalation_reason() if tainted else '此操作需要人工确认')
        except Exception as exc:
            message = (str(exc) if file_tool(spec) else
                       '会话执行权限不可用，请在桌面检查会话工作区与配置；操作没有执行。')
            return replace(decision, outcome=PermissionOutcome.DENY, code='runner-failure', message=message)

    @staticmethod
    def _approval_rule(call, spec, decision, tainted):
        from .approval import file_rule

        if (not spec.scoped_write_approval or spec.strong_confirmation or spec.risk == 'high'
                or spec.capabilities not in (ToolCapabilities(filesystem='write'),
                                             ToolCapabilities(filesystem='read-write'))
                or not decision.scope or not decision.policy_root
                or decision.required_mode not in ('', 'workspace-write')
                or not decision.resources):
            return decision
        paths = {Path(resource.path) for resource in decision.resources}
        if len(paths) != 1 or not any(resource.access == 'write' for resource in decision.resources):
            return decision
        path = paths.pop()
        if not path.is_relative_to(Path(decision.policy_root)):
            return decision
        eligible, rule = file_rule(decision.scope[0], decision.policy_root, str(path.parent), call.name)
        if rule is not None and rule[2] == 'deny':
            return replace(decision, outcome=PermissionOutcome.DENY, code='approval-rule-denied',
                           message='权限规则拒绝向此目录写入')
        # A saved authorization may never satisfy an approval raised by an injection.
        directory = str(path.parent) if eligible and not tainted and rule is None else ''
        return replace(decision, rule_directory=directory, remembered_rule=rule)

    def _resources(self, call, spec, decision, policy):
        from personai.security import execution
        from .file_sandbox import apply, for_writing
        from .policy import load_tools_config, locate_workspace_path, PathSandboxError
        from .approval import availability

        caps = spec.capabilities
        if caps.process:
            cmd_tool = command_process_tool(spec)
            if cmd_tool is not None:
                from personai.agent.tool_context import optional_current
                current = optional_current()
                sid = current[0] if current else ''
                allowed, label = cmd_tool.source(sid) if sid else (False, '没有会话')
                if not allowed:
                    return replace(decision, outcome=PermissionOutcome.DENY, code='command-source',
                                   message=f'{label}；命令没有执行')
                try:
                    bound = cmd_tool.bound_resources(call.arguments)
                    must_ask = cmd_tool.requires_confirmation(sid, call.arguments)
                except (OSError, ValueError) as exc:
                    return replace(decision, outcome=PermissionOutcome.DENY,
                                   code='command-arguments', message=f'工作目录不可用：{exc}')
                decision = replace(decision,
                                   code='command-confirmation' if must_ask else decision.code,
                                   resources=tuple(ResourceAccess(path, kind) for path, kind in bound))
            elif is_managed_plugin_tool(spec):
                from personai.agent.tool_context import optional_current
                current = optional_current()
                if current is not None:
                    allowed, label = execution.mcp_plugin_source(current[0])
                    if not allowed:
                        return replace(decision, outcome=PermissionOutcome.DENY, code='plugin-source',
                                       message=f'{label}；操作没有执行')
            else:
                try:
                    execution.backend().check_process(execution.current_world())
                except PermissionError as exc:
                    return replace(decision, outcome=PermissionOutcome.DENY,
                                   code='uncontained-process', message=str(exc))
        if caps.network:
            try:
                execution.require_network()
            except PermissionError as exc:
                return replace(decision, outcome=PermissionOutcome.DENY,
                               code='network-denied', message=str(exc))
        if not file_tool(spec) or policy is None:
            return decision
        if not callable(spec.file_targets):
            return replace(decision, outcome=PermissionOutcome.DENY,
                           code='undeclared-capability', message='文件能力缺少目标路径声明')
        cfg = apply(load_tools_config())
        required = ''
        resources = []
        try:
            targets = spec.file_targets(call.arguments, cfg)
            if not isinstance(targets, list) or not targets:
                raise ValueError('文件工具未提供目标路径')
            for path, access in targets:
                if access not in ('read', 'write') or (caps.filesystem != 'read-write' and caps.filesystem != access):
                    raise ValueError('文件访问类型与工具声明不符')
                # 0022: reads go anywhere; write targets stay in the workspace (plus session scratch dir in workspace-write).
                target_cfg = for_writing(cfg) if access == 'write' else cfg
                _, _, resolved = locate_workspace_path(path, target_cfg)
                if access == 'write':
                    from personai.security.paths import inside_skills_dir
                    if inside_skills_dir(resolved):
                        raise PathSandboxError('path is denied: sensitive or non-local path')
                resources.append(ResourceAccess(str(resolved), access))
                if access == 'write' and policy['mode'] == 'read-only':
                    required = 'workspace-write'
        except PathSandboxError as exc:
            if 'escapes workspace root' not in str(exc):
                return replace(decision, outcome=PermissionOutcome.DENY,
                               code='hard-denial', message=str(exc))
            required = 'danger-full-access'
        decision = replace(decision, resources=tuple(resources))
        if not required:
            return decision
        reason = ('当前工作区文件只读，本次操作需要写入权限。' if required == 'workspace-write'
                  else '目标超出会话工作区，本次操作需要完全文件访问授权。')
        message = f'file access denied under {policy["mode"]} mode。' + reason
        if required == 'danger-full-access' and not policy['fullAccessAvailable']:
            return replace(decision, outcome=PermissionOutcome.DENY, code='denial',
                           required_mode=required, message=message + ' 部署配置未开启完全访问。')
        if policy['approval'] == 'never':
            return replace(decision, outcome=PermissionOutcome.DENY, code='approval-disabled',
                           required_mode=required, message='本会话策略禁止请求授权；操作没有执行')
        if availability() == 'unavailable':
            from .approval import UNAVAILABLE
            return replace(decision, outcome=PermissionOutcome.DENY, code='approval-unavailable',
                           required_mode=required, message=UNAVAILABLE)
        return replace(decision, outcome=PermissionOutcome.ASK, code='file-escalation',
                       required_mode=required, strong_confirm=True, message=message)


# Channel rules checked at execution, independently of the turn's tool table.
# Each is the channel's own code; the engine only asks it. A rule can add a
# refusal and nothing else: it does not allow, approve or grant an exception.
# Only sessions of a plugin channel (decision 0013) consult a rule: such a
# session whose plugin is absent or broken is refused, and other sessions
# never depend on a plugin being present.
def _channel_refusal(spec: ToolSpec) -> str:
    """The channel rule's refusal for the current session, or ""."""
    from personai.agent.tool_context import optional_current
    current = optional_current()
    if current is None:
        return ''  # library calls outside a managed turn
    import importlib
    try:
        channels = importlib.import_module('personai.channels.plugin_channels')
        return channels.refusal(current[0], spec)
    except Exception:  # noqa: BLE001 - the core table itself failing refuses, never allows
        return '渠道安全规则检查失败；操作没有执行'


@dataclass(frozen=True)
class CommandProcessTool:
    """Built-in command tool governed by session source and permission tiers."""
    spec: ToolSpec
    source: Callable[[str], tuple]
    bound_resources: Callable[[dict], tuple]
    requires_confirmation: Callable[[str, dict], bool]


_command_process_tools: dict[int, CommandProcessTool] = {}
_managed_plugin_tools: weakref.WeakValueDictionary[int, ToolSpec] = weakref.WeakValueDictionary()


def register_command_process_tool(tool: CommandProcessTool) -> None:
    """Allow exactly this spec object through the command permission checks."""
    _command_process_tools[id(tool.spec)] = tool


def command_process_tool(spec) -> CommandProcessTool | None:
    tool = _command_process_tools.get(id(spec))
    return tool if tool is not None and tool.spec is spec else None


def register_managed_plugin_tool(spec: ToolSpec) -> None:
    """Allow exactly this host-discovered MCP/plugin ToolSpec object."""
    _managed_plugin_tools[id(spec)] = spec


def is_managed_plugin_tool(spec) -> bool:
    return _managed_plugin_tools.get(id(spec)) is spec


def refused_command_tools(registry, session_id: str) -> dict[str, str]:
    """Command process tools in this table that the session may not use."""
    refused = {}
    for spec in registry.list_specs():
        tool = command_process_tool(spec)
        if tool is None:
            continue
        try:
            allowed, label = tool.source(session_id)
        except Exception:  # noqa: BLE001 - leave the tool out rather than fail the turn
            allowed, label = False, '会话来源读取失败'
        if not allowed:
            refused[spec.name] = label
    return refused


_engine = PolicyEngine()


def get_policy_engine() -> PolicyEngine:
    return _engine
