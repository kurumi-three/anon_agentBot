"""Small, explicitly approved document exports; never overwrite existing files."""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, document_write

import hashlib
import re

from personai.platform_adapter import files as fsio

from .policy import load_tools_config
from .types import ToolResult, ToolSpec


def document_argument_error(args: dict) -> str:
    """Reject unsupported requests before permission checks or approval."""
    name, content = args.get('filename'), args.get('content')
    if (not isinstance(name, str) or len(name) > 120 or name != name.strip()
            or not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.(md|txt)', name, re.I)
            or name.startswith('.') or name.endswith((' ', '.'))
            or re.match(r'^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)', name, re.I)):
        return 'save_document 只支持在会话工作区 deliverables/ 新建单个 .md 或 .txt 文件，不能含路径或保留名，也不能修改源代码；这是工具能力限制，升格不会改变。'
    if not isinstance(content, str) or not content.strip():
        return '文档正文必须是非空文本；未执行操作。'
    return ''


def save_document(args: dict, *, config=None) -> ToolResult:
    from personai.agent.artifacts import MAX_CHECK_BYTES, safe_local_path
    from .file_sandbox import apply
    from .policy import resolve_in_workspace
    cfg = apply(config if config is not None else load_tools_config())
    name, content = args.get('filename'), args.get('content')
    if not cfg.enabled:
        return ToolResult(False, '', '文件工具已关闭')
    error = document_argument_error(args)
    if error:
        return ToolResult(False, '', error)
    if len(content.encode('utf-8')) > min(cfg.max_file_bytes, MAX_CHECK_BYTES):
        return ToolResult(False, '', '文档超过文件大小上限')
    data = content.encode('utf-8')
    relative = 'deliverables/' + name
    try:
        target = safe_local_path(cfg.workspace_root, relative, cfg, resolve_fn=resolve_in_workspace)
        fsio.make_parents(target)
        target = safe_local_path(cfg.workspace_root, relative, cfg, resolve_fn=resolve_in_workspace)
        # Exclusive creation prevents overwriting existing data, including symlinks.
        info = fsio.create_exclusive(target, data)
        receipt = dict(workspaceRoot=str(cfg.workspace_root.resolve()), path=relative,
                       sha256=hashlib.sha256(data).hexdigest(), sizeBytes=len(data), mtimeNs=info.mtime_ns)
        return ToolResult(True, f'已新建 {relative}（{len(data)} 字节）；文件存在不代表内容已验收。', artifacts=[receipt])
    except FileExistsError:
        return ToolResult(False, '', '文件已存在，未覆盖；请使用新文件名')
    except (OSError, ValueError) as exc:
        return ToolResult(False, '', f'文档未确认保存成功：{exc}。请检查后再试，不自动重试。')


def register_document_tool(registry) -> None:
    registry.register(ToolSpec(capabilities=ToolCapabilities(filesystem='write'), file_targets=document_write, scoped_write_approval=True, name='save_document', description=(
        '用户明确要求保存文档且内容明确时直接调用，在会话工作区 deliverables/ 新建 Markdown 或纯文本。'
        '只能新建，不覆盖、不修改已有文件；仅在用户要求保存文档时调用。'
        'filename 是单个 .md/.txt 文件名，content 是完整正文。不能写任意路径或修改 .py 等代码文件，升格也不改变此限制。'
        '权限检查及必要审批由运行时处理，不要先口头索要确认；只按真实工具拒绝的指引重试。'),
        parameters={'type': 'object', 'properties': {'filename': {'type': 'string'}, 'content': {'type': 'string'}},
                    'required': ['filename', 'content'], 'additionalProperties': False},
        handler=save_document, requires_confirmation=True, risk='medium', argument_error=document_argument_error))
