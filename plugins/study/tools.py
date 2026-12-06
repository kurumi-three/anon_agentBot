"""Tool contributions for the official `builtin.study` plugin."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from personai.tools.capabilities import ToolCapabilities, study_read
from personai.tools.policy import PathSandboxError, ToolsConfig, load_tools_config, resolve_in_workspace
from personai.tools.types import ToolResult, ToolSpec

_STUDY_DIR_NAME = "study"


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def _cfg(config: Optional[ToolsConfig] = None) -> ToolsConfig:
    from personai.tools.file_sandbox import apply

    return apply(config if config is not None else load_tools_config())


def tool_search_study(
    args: dict[str, Any],
    *,
    config: Optional[ToolsConfig] = None,
) -> ToolResult:
    """在 study/ 学习资料里做排序检索（BM25），返回带来源与行号的片段。"""
    from personai.learning import study_index

    cfg = _cfg(config)
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    subject = str(args.get("subject") or "").strip()
    limit = int(args.get("limit") or 5)
    limit = max(1, min(limit, 10))

    try:
        root = resolve_in_workspace(_STUDY_DIR_NAME, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(
            f"study/ 不可用：{exc}。需要目录存在且 tools.allowedPaths 包含 \"study/\"。"
        )
    if not root.is_dir():
        return _err("study/ 不是目录")

    try:
        hits = study_index.search(query, root=root, subject=subject, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _err(f"检索失败：{type(exc).__name__}: {exc}")
    if not hits:
        chunks = study_index.load_chunks(root)
        if not chunks:
            return _ok(
                "study/ 里还没有任何资料。先用 tools/study_ingest.py 把 PDF/MD 转进来。"
            )
        scope = f"（科目 {subject}）" if subject else ""
        return _ok(
            f"study/{scope} 里没有与「{query}」相关的内容。"
            "换几个更具体的术语再试，或者告诉用户教材里没找到。"
        )
    body = study_index.format_hits(hits, path_prefix=f"{_STUDY_DIR_NAME}/")
    return _ok(
        f"共 {len(hits)} 条命中（按相关度）。片段不够时用 read_file 读对应路径，"
        "start_line 取冒号后的行号：\n\n" + body
    )


def _study_import_targets(args, config):
    from personai.tools.file_sandbox import import_paths

    target, files, destination = import_paths(args, config)
    return [(str(target), "read"), *[(str(p), "read") for p in files], (str(destination), "write")]


def tool_import_study_material(args: dict[str, Any]) -> ToolResult:
    """把用户给的 PDF/MD 文件或目录转进 study/<集合>/<科目>/。

    Agent 调用遵守会话的读取边界与写入权限，产物落在固定工作区的 study/。
    非 Agent 的本地导入保留原有显式调用约定。
    """
    from personai.learning import study_ingest

    raw_path = str(args.get("path") or "").strip().strip('"').strip("'")
    subject = str(args.get("subject") or "").strip()
    if not raw_path:
        return _err("path 不能为空：告诉我文件或文件夹在哪")
    if not subject:
        return _err("subject 不能为空：这份资料属于哪一科（数学/英语/计算机基础/英语四级…）")
    collection = str(args.get("collection") or study_ingest.DEFAULT_COLLECTION).strip()
    engine = str(args.get("engine") or study_ingest.ENGINE_AUTO).strip().lower()
    if engine not in study_ingest.ENGINES:
        engine = study_ingest.ENGINE_AUTO

    from personai.agent.tool_context import optional_current

    out_root = None
    if optional_current() is not None:
        from personai.tools.file_sandbox import import_paths

        try:
            target, files, out_root = import_paths(args, _cfg())
        except (PathSandboxError, ValueError, OSError) as exc:
            return _err(f"导入未执行：{exc}")
    else:
        target = Path(raw_path).expanduser()
        files = study_ingest._collect(target)
    if not target.exists():
        return _err(f"找不到：{raw_path}")
    if not files:
        return _err(f"{raw_path} 下没有 .pdf 或 .md 文件（只支持这两种）")

    try:
        report = study_ingest.ingest_paths(
            files, subject=subject, collection=collection, engine=engine, out_root=out_root
        )
    except Exception as exc:  # noqa: BLE001
        return _err(f"导入失败：{type(exc).__name__}: {exc}")

    try:
        rel_out = report.out_dir.resolve().relative_to(study_ingest.get_app_root().resolve()).as_posix()
    except ValueError:
        rel_out = report.out_dir.as_posix()
    lines = [f"已导入到 {rel_out}/，共 {len(report.notes)} 篇笔记："]
    for name, count in report.converted:
        used = report.engines.get(name)
        tag = f"（引擎 {'MinerU' if used == study_ingest.ENGINE_MINERU else used}）" if used else ""
        lines.append(f"  + {name} → {count} 篇{tag}")
    for name, why in report.failed:
        lines.append(f"  x {name}：{why}")
    for warning in report.warnings:
        lines.append(f"  ! {warning}")
    if not report.converted:
        return _err("\n".join(lines[1:]) or "没有文件转换成功")
    lines.append("之后问相关内容我会先用 search_study 查这些资料。")
    # 收据由本地回读刚写入的笔记得到，不由模型填报；笔记不在当前工具工作区内就不登记。
    from personai.agent.artifacts import MAX_OUTPUTS, receipts_for_written_files

    receipts = receipts_for_written_files(report.notes)
    if receipts and len(report.notes) > MAX_OUTPUTS:
        lines.append(
            f"交付收据最多登记 {MAX_OUTPUTS} 篇，本次有 {len(report.notes) - MAX_OUTPUTS} 篇笔记未登记收据"
            f"（文件都已在 {rel_out}/ 下）。"
        )
    if report.used_pypdf_for_pdf:
        lines.append(
            "注意：这次 PDF 是用 pypdf 只抽文字层，公式、上下标、双栏排版可能乱码。"
            "数学类资料建议安装 MinerU（tools/setup_mineru.ps1）后重新导入。"
        )
    if report.failed:
        lines.append("失败的文件多半是扫描版（没有文字层），需要先 OCR。")
    return ToolResult(ok=True, content="\n".join(lines), artifacts=receipts)


def register_study_tools(registry, *, config: Optional[ToolsConfig] = None):
    """Register ``search_study`` and ``import_study_material`` on ``registry``."""
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(filesystem="read"),
            file_targets=study_read,
            name="search_study",
            display_name="检索学习资料",
            description=(
                "在 study/ 学习资料（教材、讲义、真题笔记）里按相关度检索，"
                "返回最相关的几段原文，带文件路径、行号和来源页码。"
                "用户问考试内容、概念定义、公式、例题时先用它查，再据原文回答并注明来源；"
                "查不到就如实说教材里没有。query 写核心术语（如「洛必达法则 条件」），"
                "不要整句照抄。subject 可按科目目录名过滤（如 数学、英语）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "核心术语，可多个"},
                    "subject": {
                        "type": "string",
                        "description": "科目/子目录名过滤，可选",
                    },
                    "limit": {"type": "integer", "description": "最多返回片段数，默认 5，最大 10"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_search_study(args, config=config),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(filesystem="read-write"),
            file_targets=_study_import_targets,
            name="import_study_material",
            display_name="导入学习资料",
            description=(
                "把用户电脑上的 PDF 或 Markdown 资料（文件或整个文件夹）转成可检索的"
                "学习笔记，存进 study/ 目录。用户说「把这个 PDF 给你」「导入这份教材」"
                "「学一下这个文件夹的资料」并给出路径时调用。必须问清科目"
                "（数学/英语/计算机基础/英语四级等）。导入后 search_study 就能查到。"
                "路径与科目明确后直接调用；由运行时检查会话写入权限并发起必要审批，不要先口头询问确认。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "PDF/MD 文件或文件夹的完整路径",
                    },
                    "subject": {
                        "type": "string",
                        "description": "科目名，决定落到 study/<集合>/<科目>/ 哪个子目录",
                    },
                    "collection": {
                        "type": "string",
                        "description": "资料集合名，默认「学习」；可按课程或主题分开",
                    },
                    "engine": {
                        "type": "string",
                        "enum": ["auto", "mineru", "pypdf"],
                        "description": "PDF 解析引擎。默认 auto：装了 MinerU 就用（公式转 LaTeX），否则 pypdf 只抽文字层",
                    },
                },
                "required": ["path", "subject"],
                "additionalProperties": False,
            },
            handler=tool_import_study_material,
            requires_confirmation=True,
            risk="medium",
        ),
        replace=True,
    )
    return registry
