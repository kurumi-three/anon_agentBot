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

_DEFAULT_ALLOWED = [
    "deliverables/",
    "personai/",
    "ui/src/",
    "knowledge/",
    "tools/",
    "roles/",
    "study/",
]

# Performance/dependency exclusions are separate from immutable credential rules.
_DEFAULT_DENIED = [f"**/{part}/**" for part in sorted(EXCLUDED_DIRECTORIES)]


@dataclass(frozen=True)
class ToolsConfig:
    enabled: bool = True
    # 4 步对「先看目录再读几个文件」这类请求根本不够：轮数用尽后模型只会
    # 说「还没读完」，用户看到的是一堆工具调用加一句道歉。8 步能走完
    # 「列目录 → 读 2-3 个关键文件 → 汇总」这条最短路径；工作台交互对话与手动任务则不设轮数上限（None）。
    max_rounds: Optional[int] = 8
    # 工具环那一跳的读超时。默认 30s 对推理模型太短:它要先想清楚该不该
    # 调工具再回,首字节常在 40s 之后。超时会退化成无工具请求,模型就开始
    # 在正文里编造工具调用(见 tools/loop.py 的 strip_fake_tool_calls)。
    tool_timeout_seconds: float = 90.0
    workspace_root: Path = field(default_factory=get_app_root)
    # 读取范围：workspace=只在工作区内（默认）；anywhere=允许任意本地绝对路径。
    # anywhere 仍拒绝硬 denylist（密钥文件）与 deniedPaths，只是不再要求落在某个根内。
    read_scope: str = "workspace"
    # 用户确认后额外开放的目录（tools.extraWorkspaceRoots）。只能用绝对路径访问，
    # 不受 allowed_paths 前缀限制，但 denied_paths 与硬 denylist 照常生效。
    extra_roots: tuple[Path, ...] = ()
    danger_full_access: bool = False
    # Set once file_sandbox.apply has bound this config to the running session,
    # so a later apply keeps a write narrowing (decision 0022).
    session_bound: bool = False
    allowed_paths: list[str] = field(default_factory=lambda: list(_DEFAULT_ALLOWED))
    denied_paths: list[str] = field(default_factory=lambda: list(_DEFAULT_DENIED))
    max_file_bytes: int = 100_000
    max_search_hits: int = 20
    max_list_entries: int = 80


def load_tools_config(
    cfg: Optional[dict[str, Any]] = None,
    *,
    workbench: bool = False,
    unattended_task: bool = False,
) -> ToolsConfig:
    """Read tools section from app-config (or provided dict)."""
    root_cfg = cfg if isinstance(cfg, dict) else load_app_config()
    section = root_cfg.get("tools") if isinstance(root_cfg, dict) else None
    if not isinstance(section, dict):
        section = {}

    enabled = bool(section.get("enabled", True))
    raw_rounds = section.get("maxRounds")
    max_rounds: Optional[int]
    if workbench:
        try:
            configured = int(raw_rounds) if raw_rounds is not None and not isinstance(raw_rounds, bool) else 0
        except (ValueError, TypeError, OverflowError):
            configured = 0
        max_rounds = configured if configured >= 1 else None
    else:
        default_rounds, ceiling = (24, 32) if unattended_task else (8, 12)
        try:
            configured_rounds = int(raw_rounds or default_rounds)
        except (ValueError, TypeError, OverflowError):
            configured_rounds = default_rounds
        max_rounds = max(1, min(configured_rounds, ceiling))

    workspace = str(section.get("workspaceRoot") or "").strip()
    workspace_root = Path(workspace).expanduser().resolve() if workspace else get_app_root()

    allowed = section.get("allowedPaths")
    if not isinstance(allowed, list):
        # 显式配置了工作区根目录时，默认放开整个根目录：默认允许列表里的
        # personai/、ui/src/ 等都是应用自身目录下的前缀，换了根之后全都不存在，
        # 继续套用会让 read_file / list_files 对所有文件都报 outside allowedPaths。
        # 未配置根目录时沿用默认允许列表。deniedPaths 与硬 denylist 仍然生效。
        allowed = [] if workspace else list(_DEFAULT_ALLOWED)
    elif workspace and allowed:
        # 显式列表可能是上一个根目录留下的：一个都命中不了说明已经失效，
        # 继续套用会让新根下的所有文件都被拒。命中不了就忽略并留日志。
        prefixes = [str(p) for p in allowed
                    if isinstance(p, str) and p.strip()
                    and not any(ch in p for ch in "*?")]
        if prefixes and not any((workspace_root / p.rstrip("/")).exists() for p in prefixes):
            _log.info("allowedPaths 在新工作区 %s 下全部不存在，已忽略", workspace_root)
            allowed = []
    denied = section.get("deniedPaths")
    if not isinstance(denied, list) or not denied:
        denied = list(_DEFAULT_DENIED)

    read_scope = str(section.get("readScope") or "workspace").strip().lower()
    if read_scope not in ("workspace", "anywhere"):
        read_scope = "workspace"

    extra_roots: list[Path] = []
    raw_extra = section.get("extraWorkspaceRoots")
    if isinstance(raw_extra, list):
        for item in raw_extra:
            resolved_extra, _reason = validate_workspace_root(str(item or ""))
            if resolved_extra is not None and resolved_extra not in extra_roots:
                extra_roots.append(resolved_extra)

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

    result = ToolsConfig(
        enabled=enabled,
        max_rounds=max_rounds,
        tool_timeout_seconds=tool_timeout,
        workspace_root=workspace_root,
        read_scope=read_scope,
        extra_roots=tuple(extra_roots),
        allowed_paths=[str(p) for p in allowed],
        denied_paths=[str(p) for p in denied],
        max_file_bytes=max_file_bytes,
        max_search_hits=max_search_hits,
        max_list_entries=max_list_entries,
    )

    if cfg is None:
        from .file_sandbox import apply
        result = apply(result)
    return result


def _match_any(rel_posix: str, patterns: list[str], *, segments=False) -> bool:
    """Match rel path against glob-ish patterns (also prefix forms like 'personai/')."""
    rel = rel_posix.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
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
            if segments and ("/" + pat.strip("/") + "/") in ("/" + rel.strip("/") + "/"):
                return True
            continue
        if fnmatch.fnmatch(rel, pat):
            return True
        # fnmatch on with-leading pattern variants
        if fnmatch.fnmatch(rel, pat.lstrip("/")):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel, pat[3:]):
            # `**/` 按惯例应匹配 0 层目录；根部的 node_modules 也要算命中。
            return True
        if segments and not pat.startswith("**/") and fnmatch.fnmatch(rel, "**/" + pat):
            return True
    return False


class PathSandboxError(ValueError):
    """Raised when a tool path escapes the workspace or hits a denylist."""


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


# 额外目录（用户确认后开放）不能整块开放这些位置：凭据库、系统目录与用户主目录。
# venv/node_modules 等也拒绝：把被依赖目录本身设成根，会让相对根的 deniedPaths
# 失效（子文件的相对路径里不再包含该目录名），属于沙箱旁路。
def validate_workspace_root(raw: str) -> tuple[Optional[Path], str]:
    """校验一个「额外可读目录」。返回 (解析后的路径, 失败原因)。

    只接受已存在的本地文件夹；磁盘根、用户主目录与凭据/系统目录一律拒绝。
    用户仍要逐次确认，这里挡的是「同意的对象本身就是雷区」的情况。
    """
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return None, "路径不能为空"
    candidate = Path(text).expanduser()
    if unsafe_local_path(candidate):
        return None, "不支持网络、设备或别名路径"
    if not candidate.is_absolute():
        return None, "请提供绝对路径（例如 D:\\myproject）"
    if str(candidate).startswith(("\\\\", "//")):
        return None, "不支持网络路径，请指定本地磁盘上的项目文件夹"
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        return None, f"路径无法解析：{exc}"
    if not resolved.is_dir():
        return None, f"目录不存在或不是文件夹：{resolved}"
    if resolved.parent == resolved:
        return None, "不能把磁盘根目录设为可读范围，请指定具体项目文件夹"
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    if home is not None and resolved == home:
        return None, "不能把整个用户主目录设为可读范围，请指定具体项目文件夹"
    parts = {part.casefold() for part in resolved.parts}
    if (sensitive_path(candidate) or sensitive_path(resolved)
            or inside_app_data(candidate) or inside_app_data(resolved)
            or inside_skills_dir(candidate) or inside_skills_dir(resolved)
            or excluded_path(resolved)):
        return None, "不能开放含凭据、应用数据或依赖的目录"
    if any(part.casefold() in SYSTEM_DIRECTORIES for part in resolved.parts):
        return None, "不能开放 Windows 系统目录"
    return resolved, ""


def workspace_roots(config: ToolsConfig) -> list[Path]:
    """主工作区 + 已确认的额外目录，顺序固定。"""
    roots = [config.workspace_root.resolve()]
    for extra in tuple(config.extra_roots or ()):
        try:
            resolved = Path(extra).resolve()
        except OSError:
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _locate_workspace_path(
    path: str | Path,
    config: ToolsConfig,
    *,
    must_exist: bool = False,
) -> tuple[Path, str, Path]:
    """把路径落到主工作区或某个额外目录上。

    返回 (命中的根, 相对该根的 posix 路径, 解析后的绝对路径)。
    allowedPaths 只有主工作区适用；额外目录本身就是用户确认过的授权范围，
    deniedPaths 与硬 denylist 对所有根源都生效。
    """
    raw = str(path or "").strip()
    if not raw:
        raise PathSandboxError("path is empty")

    primary = config.workspace_root.resolve()
    candidate = Path(raw)
    if unsafe_local_path(candidate):
        raise PathSandboxError('path is denied: sensitive or non-local path')
    if not candidate.is_absolute():
        candidate = primary / candidate
    if sensitive_path(candidate):
        raise PathSandboxError('path is denied: sensitive or non-local path')
    if not config.danger_full_access and excluded_path(candidate):
        raise PathSandboxError('path is denied: dependency directory')
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise PathSandboxError(f"cannot resolve path: {exc}") from exc

    # 多个根同时包含该路径时取最具体（最深）的那个：额外目录可能嵌套在主工作区
    # 里，用户显式授权它的意图应当优先于主工作区的 allowedPaths 前缀限制。
    matches: list[tuple[int, Path, str]] = []
    for root in workspace_roots(config):
        try:
            matches.append((len(root.parts), root, resolved.relative_to(root).as_posix()))
        except ValueError:
            continue
    anywhere = config.read_scope == "anywhere"
    if anywhere and not config.danger_full_access and str(resolved).startswith(("\\\\", "//")):
        raise PathSandboxError("path is denied: only local paths are supported")
    if matches:
        _depth, root, rel = max(matches, key=lambda item: item[0])
    elif anywhere:
        # 任意本地路径模式：不要求落在某个根内，用绝对路径参与 denylist 匹配。
        # deniedPaths 里的 **/node_modules/** 之类照样能命中绝对路径。
        root, rel = Path(resolved.anchor), resolved.as_posix()
        # 0022：工作区外放开读取后，PersonAI 自己的数据目录按真实位置拒绝
        # （打包版在 %LOCALAPPDATA%\PersonAI，名字名单拦不住）。
        if inside_app_data(candidate) or inside_app_data(resolved):
            raise PathSandboxError(f"path is denied: {rel}")
    else:
        raise PathSandboxError("path escapes workspace root")

    if unsafe_local_path(resolved) or sensitive_path(resolved):
        raise PathSandboxError(f"path is denied: {rel}")
    if not config.danger_full_access and (excluded_path(resolved)
            or _match_any(rel, config.denied_paths, segments=True)
            or _match_any(resolved.as_posix(), config.denied_paths, segments=True)):
        raise PathSandboxError(f"path is denied: {rel}")

    # If allowed_paths is non-empty, require a match (except root listing of allowed trees).
    # It narrows the primary workspace itself, so it holds for paths inside it
    # even when reads may go anywhere else (decision 0022); full access lifts it.
    if (not config.danger_full_access and root == primary and config.allowed_paths
            and not _match_any(rel, config.allowed_paths)):
        # allow the workspace root itself only for list of allowed dirs, not for reads of random files;
        # also allow read-only access to `<personai_dir>/skills/` when `.personai` sits inside `workspace_root`
        # (writes to skills remain blocked in `file_edit._check_target`).
        if rel not in ("", ".") and not inside_skills_dir(resolved):
            raise PathSandboxError(f"path is outside allowedPaths: {rel}")

    if must_exist and not resolved.exists():
        raise PathSandboxError(f"path does not exist: {rel}")
    return root, rel, resolved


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
