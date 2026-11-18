"""write_file and edit_file: change text files in the session's project (decision 0019).

After DeepSeek Harness ``packages/fs/tool-fs`` (write.ts, edit.ts) and its
``fs-observation-policy``:

- ``write_file(path, content)`` creates a file, or replaces a whole file the
  session has read; ``edit_file(path, old_string, new_string, replace_all)``
  replaces literal text, by default exactly one occurrence.
- Read before change: an existing file may be changed only after ``read_file``
  read it in this session and while its size and modification time are what
  that read saw. The model never overwrites from memory, and an edit the user
  made in their editor meanwhile is not lost. Observations live in this
  process only; after a restart the file is read again.
- Atomic: the new text goes to a sibling temporary file that then replaces the
  target, so a failure leaves the original as it was. The file's line endings
  (CRLF or LF) and a UTF-8 BOM are kept.

Where and who: only inside the session's workspace (``PolicyEngine`` resolves
write targets in the workspace even at full access), never credentials,
``.git``, dependency directories, symlinks or device paths; only sessions of
the pet space for which the owner chose a project (``editing_source``). The
permission level decides the rest: a ``workspace-write`` session writes
without asking, a ``read-only`` one asks for a one-off escalation. No switch
(decision 0020).
"""
from __future__ import annotations

import os
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

WRITE = "write_file"
EDIT = "edit_file"
MAX_FILE_BYTES = 1_000_000
_BINARY_SAMPLE = 8192

# session id -> {resolved path: (size, mtime_ns)} as read_file last saw it.
_observed: dict[str, dict[str, tuple[int, int]]] = {}
_lock = threading.Lock()


def _session_id() -> str:
    # The tool context the policy engine already bound; file_sandbox owns the
    # tools -> agent edge for it (frozen by tools/check.py, decision 0004).
    from .file_sandbox import current_session_id
    return current_session_id()


def observe(path: Path) -> None:
    """Record that this session has just read ``path`` (called by read_file)."""
    try:
        sid = _session_id()
        info = path.stat()
    except (OSError, ValueError):
        return
    with _lock:
        _observed.setdefault(sid, {})[str(path)] = (info.st_size, info.st_mtime_ns)


def _remember_written(sid: str, path: Path) -> None:
    info = path.stat()
    with _lock:
        _observed.setdefault(sid, {})[str(path)] = (info.st_size, info.st_mtime_ns)


def _unchanged_since_read(sid: str, path: Path, info: os.stat_result) -> str:
    with _lock:
        seen = _observed.get(sid, {}).get(str(path))
    if seen is None:
        return "这个文件本会话还没有读过；先用 read_file 读一遍再改。"
    if seen != (info.st_size, info.st_mtime_ns):
        return "这个文件在你读过之后被改过（可能是用户在编辑器里改的）；先用 read_file 重新读一遍再改。"
    return ""


def reset_for_tests() -> None:
    with _lock:
        _observed.clear()


def editing_source(session_id: str) -> tuple[bool, str]:
    """Which sessions may change project files (0019 ruling 4); see
    ``personai.security.execution.editing_source``."""
    from personai.security.execution import editing_source as source
    return source(session_id)


def _target(path_text: str):
    """The resolved target and the tools config for this session.

    Links are checked on the path as written, before anything resolves it
    (as ``agent.artifacts.safe_local_path`` does for save_document): the
    resolver follows a junction and only then checks the final location.
    """
    from .file_sandbox import for_writing
    from .policy import load_tools_config, resolve_in_workspace
    # Reads may go anywhere (0022); writes stay in the session's project.
    cfg = for_writing(load_tools_config())
    written = Path(path_text)
    if not written.is_absolute():
        written = cfg.workspace_root / written
    _check_target(Path(os.path.abspath(written)))
    return resolve_in_workspace(path_text, cfg), cfg


def _check_target(path: Path) -> None:
    from personai.security.paths import excluded_path, sensitive_path, unsafe_local_path
    from .policy import PathSandboxError
    if sensitive_path(path) or unsafe_local_path(path):
        raise PathSandboxError("path is denied: sensitive or non-local path")
    if excluded_path(path):
        raise PathSandboxError("path is denied: .git or dependency directory")
    for item in [path, *path.parents]:
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise PathSandboxError("path is denied: symlink or reparse point")


def _read_text(path: Path) -> tuple[str, bool, str]:
    """(text with LF endings, had BOM, newline of the file)."""
    data = path.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"文件超过 {MAX_FILE_BYTES} 字节，不能用这个工具改")
    if b"\0" in data[:_BINARY_SAMPLE]:
        raise ValueError("这是二进制文件，不能用这个工具改")
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        text = data[3 if bom else 0:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("文件不是 UTF-8 文本，不能用这个工具改") from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), bom, newline


def _encode(text: str, *, bom: bool, newline: str) -> bytes:
    text = text.replace("\r\n", "\n")
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"写入后超过 {MAX_FILE_BYTES} 字节，没有写入")
    return (b"\xef\xbb\xbf" if bom else b"") + data


def _replace_atomically(path: Path, data: bytes, *, create: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if create:
        # Exclusive creation: never clobber a file that appeared meanwhile.
        with path.open("xb") as stream:
            stream.write(data)
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temporary = tempfile.mkstemp(prefix=".personai-edit-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _diff(rel: str, before: str | None, after: str, limit: int = 4000) -> str:
    import difflib
    lines = list(difflib.unified_diff((before or "").splitlines(), after.splitlines(),
                                      fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=2))
    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit] + "\n…（差异过长，已截断）"


def _relative(path: Path, cfg) -> str:
    try:
        return path.relative_to(cfg.workspace_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _receipt(path: Path, cfg) -> list[dict]:
    from .file_sandbox import receipt_for_written_file
    receipt = receipt_for_written_file(path, config=cfg)
    return [receipt] if receipt else []


def _refused(text: str) -> ToolResult:
    return ToolResult(False, "", text)


def _source_refusal() -> str:
    try:
        allowed, label = editing_source(_session_id())
    except ValueError as exc:
        return str(exc)
    return "" if allowed else f"{label}；没有写入。"


def tool_write_file(args: dict[str, Any]) -> ToolResult:
    from .policy import PathSandboxError, sandbox_error_text
    refusal = _source_refusal()
    if refusal:
        return _refused(refusal)
    content = args.get("content")
    if not isinstance(content, str):
        return _refused("content 必须是文本；没有写入。")
    try:
        path, cfg = _target(str(args.get("path") or "").strip())
        _check_target(path)
    except PathSandboxError as exc:
        return _refused(sandbox_error_text(exc))
    sid = _session_id()
    rel = _relative(path, cfg)
    try:
        if path.exists():
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                return _refused(f"{rel} 不是普通文件；没有写入。")
            stale = _unchanged_since_read(sid, path, info)
            if stale:
                return _refused(stale)
            before, bom, newline = _read_text(path)
            data = _encode(content, bom=bom, newline=newline)
            _replace_atomically(path, data, create=False)
            verb = "已覆盖"
        else:
            before = None
            data = _encode(content, bom=False, newline="\n")
            _replace_atomically(path, data, create=True)
            verb = "已新建"
    except FileExistsError:
        return _refused(f"{rel} 刚刚被别处创建了；先用 read_file 读一遍再决定是否覆盖。")
    except (OSError, ValueError) as exc:
        return _refused(f"{exc}；没有写入。" if isinstance(exc, ValueError) else f"写入失败：{exc}；原文件没有改动。")
    _remember_written(sid, path)
    return ToolResult(True, f"{verb} {rel}（{len(data)} 字节）。\n{_diff(rel, before, content)}",
                      artifacts=_receipt(path, cfg))


def tool_edit_file(args: dict[str, Any]) -> ToolResult:
    from .policy import PathSandboxError, sandbox_error_text
    refusal = _source_refusal()
    if refusal:
        return _refused(refusal)
    old, new = args.get("old_string"), args.get("new_string")
    replace_all = args.get("replace_all") is True
    if not isinstance(old, str) or not old:
        return _refused("old_string 不能为空；没有改动。")
    if not isinstance(new, str):
        return _refused("new_string 必须是文本；没有改动。")
    if old == new:
        return _refused("old_string 与 new_string 相同，不会有任何改动。")
    try:
        path, cfg = _target(str(args.get("path") or "").strip())
        _check_target(path)
    except PathSandboxError as exc:
        return _refused(sandbox_error_text(exc))
    sid = _session_id()
    rel = _relative(path, cfg)
    try:
        info = path.stat()
    except FileNotFoundError:
        return _refused(f"{rel} 不存在；新建文件请用 write_file。")
    except OSError as exc:
        return _refused(f"读取失败：{exc}")
    if not stat.S_ISREG(info.st_mode):
        return _refused(f"{rel} 不是普通文件；没有改动。")
    stale = _unchanged_since_read(sid, path, info)
    if stale:
        return _refused(stale)
    try:
        before, bom, newline = _read_text(path)
        old_lf, new_lf = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
        count = before.count(old_lf)
        if count == 0:
            return _refused("old_string 在文件里找不到；先 read_file 确认原文（含空格和缩进）再改。没有改动。")
        if count > 1 and not replace_all:
            return _refused(f"old_string 在文件里出现了 {count} 次；给出更长、唯一的原文，"
                            "或确认要全部替换时设 replace_all=true。没有改动。")
        after = before.replace(old_lf, new_lf) if replace_all else before.replace(old_lf, new_lf, 1)
        _replace_atomically(path, _encode(after, bom=bom, newline=newline), create=False)
    except (OSError, ValueError) as exc:
        return _refused(f"{exc}；没有改动。" if isinstance(exc, ValueError) else f"写入失败：{exc}；原文件没有改动。")
    _remember_written(sid, path)
    done = f"已替换 {count} 处" if replace_all else "已替换 1 处"
    return ToolResult(True, f"{done}：{rel}。\n{_diff(rel, before, after)}", artifacts=_receipt(path, cfg))


def _write_targets(args, config):
    return [(str(args.get("path") or ""), "write")]


def _edit_targets(args, config):
    return [(str(args.get("path") or ""), "read"), (str(args.get("path") or ""), "write")]


def _write_preflight(args: dict[str, Any]) -> str:
    if not isinstance(args.get("path"), str) or not args["path"].strip():
        return "path 不能为空；没有写入。"
    if not isinstance(args.get("content"), str):
        return "content 必须是文本；没有写入。"
    return ""


def _edit_preflight(args: dict[str, Any]) -> str:
    if not isinstance(args.get("path"), str) or not args["path"].strip():
        return "path 不能为空；没有改动。"
    old, new = args.get("old_string"), args.get("new_string")
    if not isinstance(old, str) or not old:
        return "old_string 不能为空；没有改动。"
    if not isinstance(new, str):
        return "new_string 必须是文本；没有改动。"
    if old == new:
        return "old_string 与 new_string 相同，不会有任何改动。"
    return ""


def _write_card(args: dict[str, Any]) -> str:
    content = str(args.get("content") or "")
    preview = content if len(content) <= 1200 else content[:1200] + "\n…"
    return f"写入文件 {args.get('path')}（{len(content)} 字）：\n{preview}"


def _edit_card(args: dict[str, Any]) -> str:
    old, new = str(args.get("old_string") or ""), str(args.get("new_string") or "")
    clip = lambda text: text if len(text) <= 600 else text[:600] + "\n…"  # noqa: E731
    scope = "全部替换" if args.get("replace_all") is True else "替换一处"
    return f"修改文件 {args.get('path')}（{scope}）：\n- 原文：\n{clip(old)}\n+ 改为：\n{clip(new)}"


def register_file_edit_tools(registry) -> None:
    """Always registered (0020); channel tables and editing_source narrow who may use them."""
    registry.register(ToolSpec(
        capabilities=ToolCapabilities(filesystem="write"), file_targets=_write_targets,
        name=WRITE, display_name="写入文件",
        description=(
            "在会话的项目目录里新建一个 UTF-8 文本文件，或整体覆盖一个已有文件。"
            "覆盖已有文件前必须先用 read_file 读过它；局部修改请用 edit_file。"
            "只能写会话项目目录内，不能写 .git、依赖目录和凭据文件。"
            "工作区可写的会话直接写入；只读会话会请求一次写入授权。"
        ),
        parameters={"type": "object", "properties": {
            "path": {"type": "string", "description": "相对项目目录的文件路径"},
            "content": {"type": "string", "description": "完整的文件内容"},
        }, "required": ["path", "content"], "additionalProperties": False},
        handler=tool_write_file, argument_error=_write_preflight,
        confirmation_message=_write_card, requires_confirmation=True, risk="medium"))
    registry.register(ToolSpec(
        capabilities=ToolCapabilities(filesystem="read-write"), file_targets=_edit_targets,
        name=EDIT, display_name="修改文件",
        description=(
            "修改会话项目目录里一个已有的 UTF-8 文本文件：把 old_string 原样替换成 new_string。"
            "必须先用 read_file 读过这个文件；old_string 默认必须在文件里恰好出现一次，"
            "出现多次时给更长的原文，或设 replace_all=true 全部替换。new_string 为空即删除。"
            "保留文件原来的换行风格和编码。"
        ),
        parameters={"type": "object", "properties": {
            "path": {"type": "string", "description": "相对项目目录的文件路径"},
            "old_string": {"type": "string", "description": "要替换的原文，必须逐字一致"},
            "new_string": {"type": "string", "description": "替换后的文本"},
            "replace_all": {"type": "boolean", "description": "替换全部出现处，默认 false"},
        }, "required": ["path", "old_string", "new_string"], "additionalProperties": False},
        handler=tool_edit_file, argument_error=_edit_preflight,
        confirmation_message=_edit_card, requires_confirmation=True, risk="medium"))
