"""Raw tool configuration and pure workspace path checks (decision 0031).

Only depends on config, security.paths and common.log, so agent modules can
use it without pulling in the tool policy core. Session binding
(file_sandbox.apply) stays in tools.policy.load_tools_config.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .. import config as _app_config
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
    workspace_root: Path = field(default_factory=lambda: _app_config.get_app_root())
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


def load_raw_tools_config(
    cfg: Optional[dict[str, Any]] = None,
    *,
    workbench: bool = False,
    unattended_task: bool = False,
) -> ToolsConfig:
    """Parse the tools section without binding it to the running session."""
    root_cfg = cfg if isinstance(cfg, dict) else _app_config.load_app_config()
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
    workspace_root = Path(workspace).expanduser().resolve() if workspace else _app_config.get_app_root()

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

    return ToolsConfig(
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
