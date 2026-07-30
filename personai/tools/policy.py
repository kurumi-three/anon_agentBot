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
    "agent-api-token",
    ".env",
    ".env.local",
    "secrets.json",
}

_DEFAULT_ALLOWED = [
    "personai/",
    "ui/src/",
    "knowledge/",
    "tools/",
    "roles/",
    "sidecar/",
]

_DEFAULT_DENIED = [
    ".personai/model-providers.json",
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

    return ToolsConfig(
        enabled=enabled,
        max_rounds=max_rounds,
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
    deny_anti_cheat: bool = True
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
    deny_ac = bool(section.get("denyAntiCheat", True))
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
