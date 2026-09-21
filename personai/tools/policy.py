"""Tool policy: config load + path sandbox."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..config import get_app_root, load_app_config
from ..log import get_logger

_log = get_logger("tools.policy")

# Hard denylist — always blocked even if config is empty/mis-set.
_HARD_DENIED_NAMES = {
    "model-providers.json",
    "provider-secrets.json",
    "agent-api-token",
    ".env",
    ".env.local",
    "secrets.json",
}

_DEFAULT_ALLOWED = [
    "deliverables/",
    "personai/",
    "ui/src/",
    "knowledge/",
    "tools/",
    "roles/",
    "sidecar/",
    "study/",
]

_DEFAULT_DENIED = [
    ".personai/model-providers.json",
    ".personai/provider-secrets.json",
    ".personai/agent-api-token",
    "venv/",
    "**/node_modules/**",
    "**/.git/**",
    "**/__pycache__/**",
]


@dataclass(frozen=True)
class ToolsConfig:
    enabled: bool = True
    max_rounds: int = 4
    # 工具环那一跳的读超时。默认 30s 对推理模型太短:它要先想清楚该不该
    # 调工具再回,首字节常在 40s 之后。超时会退化成无工具请求,模型就开始
    # 在正文里编造工具调用(见 tools/loop.py 的 strip_fake_tool_calls)。
    tool_timeout_seconds: float = 90.0
    workspace_root: Path = field(default_factory=get_app_root)
    allowed_paths: list[str] = field(default_factory=lambda: list(_DEFAULT_ALLOWED))
    denied_paths: list[str] = field(default_factory=lambda: list(_DEFAULT_DENIED))
    max_file_bytes: int = 100_000
    max_search_hits: int = 20
    max_list_entries: int = 80


def load_tools_config(cfg: Optional[dict[str, Any]] = None) -> ToolsConfig:
    """Read tools section from app-config (or provided dict)."""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    section = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", True))
    max_rounds = int(section.get("maxRounds") or 4)
    max_rounds = max(1, min(max_rounds, 12))

    workspace = str(section.get("workspaceRoot") or "").strip()
    workspace_root = Path(workspace).expanduser().resolve() if workspace else get_app_root()

    allowed = section.get("allowedPaths")
    if not isinstance(allowed, list) or not allowed:
        allowed = list(_DEFAULT_ALLOWED)
    denied = section.get("deniedPaths")
    if not isinstance(denied, list) or not denied:
        denied = list(_DEFAULT_DENIED)

    max_file_bytes = int(section.get("maxFileBytes") or 100_000)
    max_file_bytes = max(1024, min(max_file_bytes, 2_000_000))
    max_search_hits = int(section.get("maxSearchHits") or 20)
    max_search_hits = max(1, min(max_search_hits, 100))
    max_list_entries = int(section.get("maxListEntries") or 80)
    max_list_entries = max(1, min(max_list_entries, 200))
    try:
        tool_timeout = float(section.get("toolTimeoutSeconds") or 90.0)
    except (TypeError, ValueError):
        tool_timeout = 90.0
    tool_timeout = max(10.0, min(tool_timeout, 300.0))

    return ToolsConfig(
        enabled=enabled,
        max_rounds=max_rounds,
        tool_timeout_seconds=tool_timeout,
        workspace_root=workspace_root,
        allowed_paths=[str(p) for p in allowed],
        denied_paths=[str(p) for p in denied],
        max_file_bytes=max_file_bytes,
        max_search_hits=max_search_hits,
        max_list_entries=max_list_entries,
    )


def _as_posix_rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _match_any(rel_posix: str, patterns: list[str]) -> bool:
    """Match rel path against glob-ish patterns (also prefix forms like 'personai/')."""
    rel = rel_posix.replace("\\", "/").lstrip("./")
    for raw in patterns:
        pat = str(raw or "").replace("\\", "/").strip()
        if not pat:
            continue
        # bare directory prefix: "personai/" or "personai"
        if "**" not in pat and "*" not in pat and "?" not in pat:
            prefix = pat.rstrip("/") + "/"
            if rel == pat.rstrip("/") or rel.startswith(prefix):
                return True
            # also allow matching against full-path style denied entries
            if pat in rel or rel.endswith("/" + pat.lstrip("/")):
                return True
            continue
        if fnmatch.fnmatch(rel, pat):
            return True
        # fnmatch on with-leading pattern variants
        if fnmatch.fnmatch(rel, pat.lstrip("/")):
            return True
        if not pat.startswith("**/") and fnmatch.fnmatch(rel, "**/" + pat):
            return True
    return False


class PathSandboxError(ValueError):
    """Raised when a tool path escapes the workspace or hits a denylist."""


def resolve_in_workspace(
    relative_or_absolute: str,
    config: ToolsConfig,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve a user-supplied path inside the workspace sandbox.

    Raises PathSandboxError on traversal / denylist / not-allowed.
    """
    raw = str(relative_or_absolute or "").strip()
    if not raw:
        raise PathSandboxError("path is empty")

    root = config.workspace_root.resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise PathSandboxError(f"cannot resolve path: {exc}") from exc

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathSandboxError("path escapes workspace root") from exc

    rel = _as_posix_rel(resolved, root)
    name = resolved.name.lower()
    if name in _HARD_DENIED_NAMES or name.endswith(".pem") or name.endswith(".key"):
        raise PathSandboxError(f"path is denied: {rel}")
    if _match_any(rel, config.denied_paths):
        raise PathSandboxError(f"path is denied: {rel}")

    # If allowed_paths is non-empty, require a match (except root listing of allowed trees).
    if config.allowed_paths and not _match_any(rel, config.allowed_paths):
        # allow the workspace root itself only for list of allowed dirs, not for reads of random files
        if rel not in ("", "."):
            raise PathSandboxError(f"path is outside allowedPaths: {rel}")

    if must_exist and not resolved.exists():
        raise PathSandboxError(f"path does not exist: {rel}")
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


# ── 自改代码(selfEdit):默认关闭,须在 app-config 显式开启 ──

@dataclass(frozen=True)
class SelfEditConfig:
    enabled: bool = False
    timeout_seconds: int = 600
    cli_path: str = ""
    max_diff_bytes: int = 1_000_000


def load_selfedit_config(cfg: Optional[dict[str, Any]] = None) -> SelfEditConfig:
    """读 tools.selfEdit 段。缺省全关:模型看不到 propose_code_change 工具。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("selfEdit") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", False))
    timeout_s = int(section.get("timeoutSeconds") or 600)
    timeout_s = max(60, min(timeout_s, 3600))
    cli_path = str(section.get("cliPath") or "").strip()
    max_diff = int(section.get("maxDiffBytes") or 1_000_000)
    max_diff = max(10_000, min(max_diff, 20_000_000))
    return SelfEditConfig(
        enabled=enabled,
        timeout_seconds=timeout_s,
        cli_path=cli_path,
        max_diff_bytes=max_diff,
    )


# ── UI 自动化(uiAutomation):默认关闭；开启后模型才看得到点击/按键工具 ──

@dataclass(frozen=True)
class UIAutomationConfig:
    """写操作权限。enabled 默认 False —— 关着时连工具 schema 都不注册。"""

    enabled: bool = False
    # 空列表 = 不限制进程；非空则进程名必须命中其一（支持 "game*" 前缀、忽略 .exe）
    allowed_processes: list[str] = field(default_factory=list)
    deny_anti_cheat: bool = False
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
        allowed = [str(x).strip() for x in raw_allow if str(x).strip()]
    else:
        allowed = []
    deny_ac = bool(section.get("denyAntiCheat", False))
    require_fg = bool(section.get("requireForeground", False))
    max_fail = int(section.get("maxConsecutiveFailures") or 3)
    max_fail = max(1, min(max_fail, 20))
    return UIAutomationConfig(
        enabled=enabled,
        allowed_processes=allowed,
        deny_anti_cheat=deny_ac,
        require_foreground=require_fg,
        max_consecutive_failures=max_fail,
    )


# ── 联网(webAccess):默认关闭；关着时模型连 web_search/web_fetch 的 schema 都看不到 ──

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
    """联网权限。enabled 默认 False —— 关着时连工具 schema 都不注册。"""

    enabled: bool = False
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
    # 站点取数规则库 + JS 空壳页自救(见 tools/site_rules.py)。
    # 默认开:只在「正常抓取已经失败」之后才动作,且只打同源地址。
    site_rules_enabled: bool = True


def load_webaccess_config(cfg: Optional[dict[str, Any]] = None) -> WebAccessConfig:
    """读 tools.webAccess 段。缺省全关。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("webAccess") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", False))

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

    site_rules = bool(section.get("siteRules", True))

    return WebAccessConfig(
        enabled=enabled,
        max_results=max_results,
        max_page_bytes=max_page_bytes,
        timeout_seconds=timeout_s,
        allowed_domains=allowed,
        denied_domains=denied,
        search_backend=backend,
        site_rules_enabled=site_rules,
    )


# ── 自管权限(selfConfig):桌宠自己开关能力。默认关闭 ──

# 桌宠只能开关这两类能力。selfEdit(自改代码)与 selfConfig(本元能力)
# 物理排除在外:前者能改代码、后者能自我提权,都不该由模型自己打开。
SELF_CONFIG_ALLOWED_CAPABILITIES: tuple[str, ...] = ("webAccess", "uiAutomation")

# 报给用户听的中文名（语音确认时念这个，不念驼峰英文）
CAPABILITY_LABELS: dict[str, str] = {
    "webAccess": "联网工具",
    "uiAutomation": "界面自动化点击",
}


def capability_label(name: str) -> str:
    key = str(name or "").strip()
    return CAPABILITY_LABELS.get(key, key or "未知能力")


@dataclass(frozen=True)
class SelfConfigConfig:
    """自管权限。enabled 默认 False —— 关着时连 set_capability 的 schema 都不注册。"""

    enabled: bool = False
    # 语音确认等待用户回答的秒数；超时视作拒绝
    confirm_timeout_seconds: float = 25.0


def load_selfconfig_config(cfg: Optional[dict[str, Any]] = None) -> SelfConfigConfig:
    """读 tools.selfConfig 段。缺省全关。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("selfConfig") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", False))
    timeout_s = float(section.get("confirmTimeoutSeconds") or 25.0)
    timeout_s = max(5.0, min(timeout_s, 120.0))
    return SelfConfigConfig(enabled=enabled, confirm_timeout_seconds=timeout_s)


# ── 自学技能(learnSkill):默认关闭。开启后模型可把审查通过的笔记装进 knowledge/ ──


@dataclass(frozen=True)
class LearnSkillConfig:
    """自学技能。enabled 默认 False —— 关着时连 learn_skill 的 schema 都不注册。"""

    enabled: bool = False
    # 单个技能内容上限（对齐 HanaAgent 的 50KB）
    max_bytes: int = 50_000
    # 安全审查超时
    review_timeout_seconds: float = 30.0


@dataclass(frozen=True)
class ScheduleConfig:
    """定时任务管理。桌宠可按用户口头要求建/删定时任务；建删都要确认。"""

    enabled: bool = False


def load_schedule_config(cfg: Optional[dict[str, Any]] = None) -> ScheduleConfig:
    """读 tools.schedule 段。缺省全关。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("schedule") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}
    return ScheduleConfig(enabled=bool(section.get("enabled", False)))


def load_learnskill_config(cfg: Optional[dict[str, Any]] = None) -> LearnSkillConfig:
    """读 tools.learnSkill 段。缺省全关。"""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    tools = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    section = tools.get("learnSkill") if isinstance(tools, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", False))
    max_bytes = int(section.get("maxBytes") or 50_000)
    max_bytes = max(1_000, min(max_bytes, 500_000))
    review_timeout = float(section.get("reviewTimeoutSeconds") or 30.0)
    review_timeout = max(5.0, min(review_timeout, 120.0))
    return LearnSkillConfig(
        enabled=enabled, max_bytes=max_bytes, review_timeout_seconds=review_timeout
    )
