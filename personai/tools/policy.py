"""Tool policy: config load + path sandbox."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..config import get_app_root, load_app_config
from personai.security.paths import (sensitive_path, excluded_path, unsafe_local_path, inside_app_data,
                                     inside_skills_dir, SYSTEM_DIRECTORIES, EXCLUDED_DIRECTORIES)
from personai.common.log import get_logger

_log = get_logger("tools.policy")

# Raw config and pure path checks live in tool_config (decision 0031); they
# stay importable from here for existing callers and tests.
from personai.tools.tool_config import (  # noqa: F401
    _DEFAULT_ALLOWED, _DEFAULT_DENIED, ToolsConfig, PathSandboxError, _match_any,
    validate_workspace_root, workspace_roots, _locate_workspace_path, load_raw_tools_config,
)


def load_tools_config(
    cfg: Optional[dict[str, Any]] = None,
    *,
    workbench: bool = False,
    unattended_task: bool = False,
) -> ToolsConfig:
    """Read tools section from app-config (or provided dict).

    Without an explicit dict the result is bound to the running session
    (file_sandbox.apply, decision 0022)."""
    result = load_raw_tools_config(cfg if isinstance(cfg, dict) else load_app_config(),
                                   workbench=workbench, unattended_task=unattended_task)
    if cfg is None:
        from .file_sandbox import apply
        result = apply(result)
    return result


# 沙箱拒绝的三种性质，回给模型的下一步完全不同。混为一谈的代价很具体：
# 只回 `path escapes workspace root` 时，模型把它当成「读不了」，直接向用户
# 复述 —— 而 request_workspace_access 就在工具表里，批准一次就能读。
_DENIED_MARK = "denied"
_NOT_FOUND_MARK = "does not exist"
_SCOPE_MARKS = ("escapes workspace root", "outside allowedPaths")


def sandbox_error_text(exc: Exception) -> str:
    """把沙箱拒绝翻译成模型能直接执行（或直接放弃）的下一步。

    分三类而不是一律加长：
    - 越界：可以申请授权，说清两条合法出路，并劝阻换写法重试；
    - 硬拒绝（凭据/密钥/依赖目录）：申请也不会过，明确要求不要重试；
    - 路径不存在/无法解析：是输入问题，与权限无关，别让模型去申请授权。
    """
    text = str(exc)
    if _DENIED_MARK in text:
        return (
            f"{text}\n"
            "这是硬性拒绝（凭据、密钥或依赖目录），申请授权也不会通过。"
            "不要重试，也不要换写法绕过，直接告诉用户这个路径读不了。"
        )
    if any(mark in text for mark in _SCOPE_MARKS):
        return (
            f"{text}\n"
            "这是读取范围的限制，不是文件不存在，换一种写法重试也不会成功。"
            "宿主会在原调用上直接发起审批；不要添加权限参数或为了审批重复调用。"
            "当前环境不能审批时，请选择目标目录创建新会话。已有会话工作区固定，不能通过修改全局目录扩大范围。"
        )
    if _NOT_FOUND_MARK in text:
        return f"{text}\n路径不存在。先用 list_files 看上级目录，不要凭空猜文件名。"
    return text


def locate_workspace_path(path, config, *, must_exist=False):
    from personai.security.execution import resolve_path
    return resolve_path(path, config, must_exist=must_exist)


PLUGIN_ISOLATION_MODES = ("trusted", "sandboxed")


@dataclass(frozen=True)
class PluginIsolationSetting:
    """Host configuration for how python-stdio plugins run (decision 0008).

    ``mode`` comes from ``tools.pluginIsolation`` and is the only switch.
    ``runtime`` is the configured runtime directory (``tools.isolatedRuntime``);
    in sandboxed mode without one, the runtime shipped with the portable build;
    otherwise None. ``error`` is non-empty when the configuration is
    unusable; callers must refuse rather than fall back to the trusted launch.
    The model and plugin manifests never set any of this.
    """
    mode: str
    runtime: Optional[Path]
    error: str = ""


def plugin_isolation_setting() -> PluginIsolationSetting:
    section = load_app_config().get("tools")
    section = section if isinstance(section, dict) else {}
    raw_mode = section.get("pluginIsolation")
    raw_runtime = str(section.get("isolatedRuntime") or "").strip()
    runtime = None
    runtime_error = ""
    if raw_runtime:
        try:
            runtime = Path(raw_runtime).expanduser().resolve()
        except OSError:
            runtime = Path(raw_runtime)
            runtime_error = f"受限运行时路径无法解析：{raw_runtime}"
        else:
            if not runtime.is_dir():
                runtime_error = f"受限运行时目录不存在：{runtime}"

    mode = str(raw_mode).strip().lower() if raw_mode is not None else ""
    if mode == "":
        if raw_runtime:
            # A runtime path alone never decides the mode. Ambiguous configuration
            # is refused rather than guessed in either direction.
            return PluginIsolationSetting(
                "sandboxed", runtime,
                "已配置受限运行时，但没有设置 tools.pluginIsolation；请设为 sandboxed 或 trusted。")
        return PluginIsolationSetting("trusted", None)
    if mode not in PLUGIN_ISOLATION_MODES:
        # An unknown value fails closed: treated as sandboxed and refused.
        return PluginIsolationSetting(
            "sandboxed", runtime, f"tools.pluginIsolation 只能是 trusted 或 sandboxed，当前为 {raw_mode!r}。")
    if mode == "trusted":
        # Trusted mode does not use the runtime, so a bad runtime path does not block it.
        return PluginIsolationSetting("trusted", runtime)
    if not raw_runtime:
        # The shipped runtime only supplies an interpreter; the mode above is
        # still the host's explicit choice.
        from personai.plugins.bundled_runtime import bundled_runtime_dir
        bundled = bundled_runtime_dir()
        if bundled is not None:
            return PluginIsolationSetting("sandboxed", bundled)
        return PluginIsolationSetting(
            "sandboxed", None, "受限模式需要受限运行时；当前版本没有内置运行时，也未配置 tools.isolatedRuntime。")
    return PluginIsolationSetting("sandboxed", runtime, runtime_error)


def match_workspace_path(path: str | Path, config: ToolsConfig) -> Optional[tuple[Path, str, Path]]:
    """同 locate_workspace_path，但被拒绝时返回 None（用于遍历时逐项过滤）。"""
    try:
        return locate_workspace_path(path, config)
    except PathSandboxError:
        return None


def resolve_in_workspace(
    relative_or_absolute: str,
    config: ToolsConfig,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve a user-supplied path inside the workspace sandbox.

    Raises PathSandboxError on traversal / denylist / not-allowed.
    """
    _root, _rel, resolved = locate_workspace_path(
        relative_or_absolute, config, must_exist=must_exist
    )
    return resolved


def is_tools_enabled_for_target(target: Optional[dict], config: Optional[ToolsConfig] = None) -> bool:
    """Global switch + per-target capabilities.tools (opt-in on agent targets).

    - tools.enabled=false → always off
    - target.capabilities.tools explicit → honor it
    - agent target without the flag → off (zero regression for bare targets/tests)
    - no target (e.g. companion chat_panel) → follow global enabled
    """
    cfg = config or load_tools_config()
    if not cfg.enabled:
        return False
    if not isinstance(target, dict):
        return True
    caps = target.get("capabilities")
    if isinstance(caps, dict) and "tools" in caps:
        return bool(caps.get("tools"))
    return False


# ── UI 自动化(uiAutomation):默认关闭；开启后模型才看得到点击/按键工具 ──

UI_AUTOMATION_ALLOWLIST_REQUIRED = (
    "UI 自动化未配置进程白名单；请先在设置里填写允许操作的进程名"
    "（系统 → 游戏陪玩；tools.uiAutomation.allowedProcesses）。"
)


@dataclass(frozen=True)
class UIAutomationConfig:
    """写操作权限。enabled 默认 False —— 关着时连工具 schema 都不注册。"""

    enabled: bool = False
    # 空列表拒绝所有操作；非空则进程名必须命中其一（支持 "game*" 前缀、忽略 .exe）
    allowed_processes: list[str] = field(default_factory=list)
    require_foreground: bool = False
    max_consecutive_failures: int = 3


def load_uiautomation_config(cfg: Optional[dict[str, Any]] = None) -> UIAutomationConfig:
    """读 tools.uiAutomation 段。缺省全关。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("uiAutomation") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", False))
    raw_allow = section.get("allowedProcesses")
    if isinstance(raw_allow, list):
        allowed = [x.strip() for x in raw_allow if isinstance(x, str) and x.strip()]
    else:
        allowed = []
    require_fg = bool(section.get("requireForeground", False))
    max_fail = int(section.get("maxConsecutiveFailures") or 3)
    max_fail = max(1, min(max_fail, 20))
    return UIAutomationConfig(
        enabled=enabled,
        allowed_processes=allowed,
        require_foreground=require_fg,
        max_consecutive_failures=max_fail,
    )


# ── 联网(webAccess)：web_search/web_fetch 始终可用（0020 去掉了开关）；
# 管控靠会话封网、域名黑白名单与按渠道的工具名单 ──

# 内网与云元数据端点:模型被提示词注入时最容易被诱导去打的地方,硬编码进默认拒绝。
# 用户改配置也不该把这些放出去,所以另有一份 _HARD_DENIED_HOSTS 在 web.py 里兜底。
_DEFAULT_DENIED_DOMAINS = [
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "::1",
    "169.254.169.254",          # AWS/GCP/Azure 实例元数据
    "metadata.google.internal",
    "*.internal",
    "*.local",
]


@dataclass(frozen=True)
class WebAccessConfig:
    """联网工具的参数。0020 起没有开关：enabled 恒为 True，只为旧调用方保留。"""

    enabled: bool = True
    max_results: int = 5
    max_page_bytes: int = 120_000
    timeout_seconds: float = 20.0
    # 空列表 = 除黑名单外都允许；非空则只允许命中其一的域名（支持 "*.example.com"）
    allowed_domains: list[str] = field(default_factory=list)
    denied_domains: list[str] = field(
        default_factory=lambda: list(_DEFAULT_DENIED_DOMAINS)
    )
    # ddgs 的后端选择："auto" 让库自己挑（某家限流了换一家）
    search_backend: str = "auto"
    # ddgs 的检索区域。留空 = 按查询语言推断（中文 cn-zh，其余 us-en）。
    # 不能一直用 ddgs 的 us-en 默认值：中文查询会大面积为空（见 web.py）。
    search_region: str = ""
    # 站点取数规则库 + JS 空壳页自救(见 tools/site_rules.py)。
    # 默认开:只在「正常抓取已经失败」之后才动作,且只打同源地址。
    site_rules_enabled: bool = True


def load_webaccess_config(cfg: Optional[dict[str, Any]] = None) -> WebAccessConfig:
    """读 tools.webAccess 段。旧配置里的 enabled 忽略（0020）。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("webAccess") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    max_results = int(section.get("maxResults") or 5)
    max_results = max(1, min(max_results, 20))

    max_page_bytes = int(section.get("maxPageBytes") or 120_000)
    max_page_bytes = max(2_000, min(max_page_bytes, 1_000_000))

    timeout_s = float(section.get("timeoutSeconds") or 20.0)
    timeout_s = max(3.0, min(timeout_s, 60.0))

    raw_allow = section.get("allowedDomains")
    allowed = (
        [str(x).strip().lower() for x in raw_allow if str(x).strip()]
        if isinstance(raw_allow, list)
        else []
    )

    raw_deny = section.get("deniedDomains")
    if isinstance(raw_deny, list) and raw_deny:
        denied = [str(x).strip().lower() for x in raw_deny if str(x).strip()]
    else:
        denied = list(_DEFAULT_DENIED_DOMAINS)

    backend = str(section.get("searchBackend") or "auto").strip() or "auto"
    region = str(section.get("searchRegion") or "").strip()

    site_rules = bool(section.get("siteRules", True))

    return WebAccessConfig(
        max_results=max_results,
        max_page_bytes=max_page_bytes,
        timeout_seconds=timeout_s,
        allowed_domains=allowed,
        denied_domains=denied,
        search_backend=backend,
        search_region=region,
        site_rules_enabled=site_rules,
    )


# ── 确认等待时长（tools.selfConfig.confirmTimeoutSeconds）──
# 0020 删除了 set_capability 与它的开关；这一段只剩所有工具确认共用的等待时长。


@dataclass(frozen=True)
class SelfConfigConfig:
    """确认等待时长。enabled 恒为 False，只为旧调用方保留（0020）。"""

    enabled: bool = False
    # 等待用户回答确认的秒数；超时视作拒绝
    confirm_timeout_seconds: float = 25.0


def load_selfconfig_config(cfg: Optional[dict[str, Any]] = None) -> SelfConfigConfig:
    """读 tools.selfConfig.confirmTimeoutSeconds。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("selfConfig") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    timeout_s = float(section.get("confirmTimeoutSeconds") or 25.0)
    timeout_s = max(5.0, min(timeout_s, 120.0))
    return SelfConfigConfig(confirm_timeout_seconds=timeout_s)


# ── 自学技能(learnSkill)：始终可用（0020），每次学习都要确认 ──


@dataclass(frozen=True)
class LearnSkillConfig:
    """自学技能的参数。0020 起没有开关：enabled 恒为 True，只为旧调用方保留。"""

    enabled: bool = True
    # 单个技能内容上限（对齐 HanaAgent 的 50KB）
    max_bytes: int = 50_000
    # 安全审查超时
    review_timeout_seconds: float = 30.0


@dataclass(frozen=True)
class ScheduleConfig:
    """定时任务管理。0020 起没有开关：enabled 恒为 True；建/删都要确认。"""

    enabled: bool = True


def load_schedule_config(cfg: Optional[dict[str, Any]] = None) -> ScheduleConfig:
    """旧配置里的 tools.schedule.enabled 忽略（0020）。"""
    return ScheduleConfig()


def load_learnskill_config(cfg: Optional[dict[str, Any]] = None) -> LearnSkillConfig:
    """读 tools.learnSkill 段。旧配置里的 enabled 忽略（0020）。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("learnSkill") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    max_bytes = int(section.get("maxBytes") or 50_000)
    max_bytes = max(1_000, min(max_bytes, 500_000))
    review_timeout = float(section.get("reviewTimeoutSeconds") or 30.0)
    review_timeout = max(5.0, min(review_timeout, 120.0))
    return LearnSkillConfig(max_bytes=max_bytes, review_timeout_seconds=review_timeout)
