"""Small, explicitly approved document exports; never overwrite existing files."""
from __future__ import annotations

import hashlib
import os
import re

from .policy import load_tools_config
from .types import ToolResult, ToolSpec


def save_document(args: dict, *, config=None) -> ToolResult:
    from personai.agent.artifacts import MAX_CHECK_BYTES, safe_local_path
    cfg = config or load_tools_config()
    name, content = args.get('filename'), args.get('content')
    if not cfg.enabled:
        return ToolResult(False, '', '文件工具已关闭')
    if (not isinstance(name, str) or len(name) > 120 or name != name.strip()
            or not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.(md|txt)', name, re.I)
            or name.startswith('.') or name.endswith((' ', '.'))
            or re.match(r'^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)', name, re.I)):
        return ToolResult(False, '', '文件名只能是单个 .md 或 .txt 名称，不能含路径或保留名')
    if not isinstance(content, str) or not content.strip() or len(content.encode('utf-8')) > min(cfg.max_file_bytes, MAX_CHECK_BYTES):
        return ToolResult(False, '', '文档为空或超过文件大小上限')
    data = content.encode('utf-8')
    relative = 'deliverables/' + name
    try:
        target = safe_local_path(cfg.workspace_root, relative, cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        target = safe_local_path(cfg.workspace_root, relative, cfg)
        # Exclusive creation prevents overwriting existing data, including symlinks.
        with target.open('xb') as stream:
            stream.write(data)
            stream.flush()
            info = os.fstat(stream.fileno())
        receipt = dict(workspaceRoot=str(cfg.workspace_root.resolve()), path=relative,
                       sha256=hashlib.sha256(data).hexdigest(), sizeBytes=len(data), mtimeNs=info.st_mtime_ns)
        return ToolResult(True, f'已新建 {relative}（{len(data)} 字节）；文件存在不代表内容已验收。', artifacts=[receipt])
    except FileExistsError:
        return ToolResult(False, '', '文件已存在，未覆盖；请使用新文件名')
    except (OSError, ValueError) as exc:
        return ToolResult(False, '', f'文档未确认保存成功：{exc}。请检查后再试，不自动重试。')


def register_document_tool(registry) -> None:
    registry.register(ToolSpec(name='save_document', description=(
        '经用户确认后，在工作区 deliverables/ 新建 Markdown 或纯文本交付文档。'
        '只能新建，不覆盖、不修改已有文件；仅在用户要求保存文档时调用。'
        'filename 是单个 .md/.txt 文件名，content 是完整正文。'),
        parameters={'type': 'object', 'properties': {'filename': {'type': 'string'}, 'content': {'type': 'string'}},
                    'required': ['filename', 'content'], 'additionalProperties': False},
        handler=save_document, requires_confirmation=True, risk='medium'))
