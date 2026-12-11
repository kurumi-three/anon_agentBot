"""Builtin read-only tools for PersonAI agents."""
from __future__ import annotations
from personai.tools.capabilities import ToolCapabilities, path_read

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from personai.perception import context_provider
from personai.platform_adapter import files as fsio
from personai.memory import decision_cards
from personai.prompts import knowledge_loader
from personai.common.log import get_logger
from .policy import (
    PathSandboxError,
    ToolsConfig,
    load_tools_config,
    match_workspace_path,
    resolve_in_workspace,
    sandbox_error_text,
)
from .registry import ToolRegistry
from .types import ToolResult, ToolSpec

_log = get_logger("tools.builtin")

# Walks skip dependency trees, caches and virtual environments; the list lives
# with the file adapter (0022). Kept as a name here for list_files' filter.
_SKIP_DIR_NAMES = fsio.SKIP_DIR_NAMES

_SEARCH_PER_FILE_DEFAULT = 3


def _cfg(config: Optional[ToolsConfig] = None) -> ToolsConfig:
    from .file_sandbox import apply
    return apply(config if config is not None else load_tools_config())


def _ok(text: str) -> ToolResult:
    return ToolResult(ok=True, content=text)


def _err(text: str) -> ToolResult:
    return ToolResult(ok=False, content="", error=text)


def tool_get_screen_summary(_args: dict[str, Any]) -> ToolResult:
    try:
        vis = context_provider.read_vision_context()
    except Exception as exc:  # noqa: BLE001
        return _err(f"read vision context failed: {exc}")
    if not vis:
        return _ok(
            "暂无新鲜屏幕摘要。可能原因：屏幕感知未开启、vision 模型调用失败、"
            "或摘要已超过新鲜度窗口（默认 5 分钟）。"
        )
    summary = str(vis.get("summary") or "").strip()
    age = vis.get("_ageSeconds")
    age_txt = ""
    try:
        age_txt = f"（约 {max(0, int(float(age)))} 秒前）"
    except (TypeError, ValueError):
        pass
    if not summary:
        return _ok(f"屏幕摘要为空{age_txt}。")
    return _ok(f"当前屏幕概况{age_txt}：{summary}")


def tool_get_code_context(_args: dict[str, Any]) -> ToolResult:
    try:
        ctx = context_provider.read_code_context()
    except Exception as exc:  # noqa: BLE001
        return _err(f"read code context failed: {exc}")
    if not ctx:
        return _ok(
            "暂无新鲜代码上下文。可能原因：代码监听未开启，或最近改动已超过新鲜度窗口。"
        )
    text = context_provider.format_code_context_for_prompt(ctx)
    return _ok(text or "代码上下文存在但无可渲染的改动列表。")


def tool_list_files(args: dict[str, Any], *, config: Optional[ToolsConfig] = None) -> ToolResult:
    cfg = _cfg(config)
    path = str(args.get("path") or ".").strip() or "."
    glob_pat = str(args.get("glob") or "*").strip() or "*"
    try:
        root = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if not fsio.is_dir(root):
        return _err(f"not a directory: {path}")

    entries: list[str] = []
    try:
        # Non-recursive by default; ** makes it recursive.
        for item in sorted(fsio.glob(root, glob_pat), key=lambda p: p.as_posix()):
            # skip heavy trees
            parts = set(item.parts)
            if parts & _SKIP_DIR_NAMES:
                continue
            # 主工作区内外统一走同一套判定；额外目录里的条目用绝对路径回报，
            # 这样模型下一步 read_file 原样传回也能命中（相对路径只对主工作区成立）。
            matched = match_workspace_path(item, cfg)
            if matched is None:
                continue
            matched_root, rel, resolved_item = matched
            display = rel if matched_root == cfg.workspace_root.resolve() else resolved_item.as_posix()
            kind = "dir" if fsio.is_dir(item) else "file"
            entries.append(f"{kind}\t{display}")
            if len(entries) >= cfg.max_list_entries:
                entries.append(f"… truncated at {cfg.max_list_entries}")
                break
    except OSError as exc:
        return _err(f"list failed: {exc}")

    if not entries:
        return _ok(f"(empty) path={path} glob={glob_pat}")
    return _ok("\n".join(entries))


def tool_read_file(args: dict[str, Any], *, config: Optional[ToolsConfig] = None) -> ToolResult:
    cfg = _cfg(config)
    path = str(args.get("path") or "").strip()
    if not path:
        return _err("path is required")
    start_line = int(args.get("start_line") or 1)
    max_lines = int(args.get("max_lines") or 200)
    start_line = max(1, start_line)
    max_lines = max(1, min(max_lines, 400))

    try:
        file_path = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if not fsio.is_file(file_path):
        return _err(f"not a file: {path}")

    try:
        size = fsio.info(file_path).size
    except OSError as exc:
        return _err(f"stat failed: {exc}")
    if size > cfg.max_file_bytes:
        return _err(
            f"file too large ({size} bytes > maxFileBytes {cfg.max_file_bytes}); "
            "read a smaller file or raise the limit carefully"
        )

    try:
        text = fsio.read_text(file_path)
    except OSError as exc:
        return _err(f"read failed: {exc}")
    # 0019: edit_file / write_file change only files this session has read.
    from .file_edit import observe
    observe(file_path)

    # Mask before slicing so partial reads cannot expose multiline credentials.
    from personai.agent.tool_evidence import redact_text
    text = redact_text(text, limit=None, preserve_lines=True)
    lines = text.splitlines()
    end = min(len(lines), start_line - 1 + max_lines)
    chunk = lines[start_line - 1 : end]
    numbered = [f"{start_line + i:>5}|{line}" for i, line in enumerate(chunk)]
    header = (
        f"file={path} lines={start_line}-{end} of {len(lines)} "
        f"bytes={size}"
    )
    body = "\n".join(numbered) if numbered else "(empty range)"
    return _ok(header + "\n" + body)


def tool_search_workspace(
    args: dict[str, Any],
    *,
    config: Optional[ToolsConfig] = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> ToolResult:
    cfg = _cfg(config)
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    path = str(args.get("path") or ".").strip() or "."
    max_hits = int(args.get("max_hits") or cfg.max_search_hits)
    max_hits = max(1, min(max_hits, cfg.max_search_hits))

    try:
        root = resolve_in_workspace(path, cfg, must_exist=True)
    except PathSandboxError as exc:
        return _err(sandbox_error_text(exc))
    if fsio.is_file(root):
        roots = [root]
    else:
        try:
            roots = list(fsio.walk_text_files(root, should_stop))
        except OSError as exc:
            return _err(f"walk failed: {exc}")
    if should_stop():
        return _err("搜索已取消")

    # 多词查询:空格分隔,每个词独立匹配(大小写不敏感)。原先只认整句子串,
    # 「洛必达 条件」这种两个词就查不到。
    terms = [t for t in query.lower().split() if t]
    if not terms:
        return _err("query is required")
    per_file = int(args.get("per_file") or _SEARCH_PER_FILE_DEFAULT)
    per_file = max(1, min(per_file, max_hits))

    # 每个文件:命中的词数、命中行(按行内命中词数排序)。文件按「命中词数多 →
    # 命中行多」排序,再各取前 per_file 行。这样高频词不会被字母序第一个
    # 文件霸占全部名额,多词查询里同时命中所有词的文件也会排前面。
    ranked: list[tuple[int, int, str, list[tuple[int, int, str]]]] = []
    primary_root = cfg.workspace_root.resolve()
    for file_path in roots:
        if should_stop():
            return _err("搜索已取消")
        matched = match_workspace_path(file_path, cfg)
        if matched is None:
            continue
        matched_root, rel, resolved_file = matched
        # 额外目录用绝对路径回报，保证返回的路径能原样交给 read_file。
        display = rel if matched_root == primary_root else resolved_file.as_posix()
        text = fsio.read_limited(file_path, cfg.max_file_bytes)
        if text is None:
            continue
        from personai.agent.tool_evidence import redact_text
        text = redact_text(text, limit=None, preserve_lines=True)
        matched_terms: set[str] = set()
        lines: list[tuple[int, int, str]] = []  # (-命中词数, 行号, 片段)
        for i, line in enumerate(text.splitlines(), start=1):
            lowered = line.lower()
            hit_terms = [t for t in terms if t in lowered]
            if not hit_terms:
                continue
            matched_terms.update(hit_terms)
            snippet = line.strip()
            if len(snippet) > 200:
                snippet = snippet[:200] + "…"
            lines.append((-len(hit_terms), i, snippet))
        if not lines:
            continue
        lines.sort()
        ranked.append((-len(matched_terms), -len(lines), display, lines[:per_file]))
    ranked.sort()

    hits: list[str] = []
    total_files = len(ranked)
    for _neg_terms, _neg_lines, rel, lines in ranked:
        for _neg, i, snippet in sorted(lines, key=lambda p: p[1]):
            hits.append(f"{rel}:{i}: {snippet}")
            if len(hits) >= max_hits:
                break
        if len(hits) >= max_hits:
            break
    if not hits:
        return _ok(f"no matches for {query!r} under {path}")
    header = f"{total_files} 个文件命中，按相关度排序，每文件最多 {per_file} 行："
    return _ok(header + "\n" + "\n".join(hits))


def tool_search_knowledge(args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query is required")
    limit = int(args.get("limit") or 5)
    limit = max(1, min(limit, 10))

    parts: list[str] = []

    try:
        docs = knowledge_loader.select_relevant_docs(
            knowledge_loader.load_knowledge_docs(),
            query,
            max_docs=limit,
        )
        if docs:
            parts.append("## knowledge/")
            for doc in docs:
                body = doc.content.strip()
                if len(body) > 800:
                    body = body[:800] + "…"
                parts.append(f"### {doc.title} ({doc.relative_path})\n{body}")
    except Exception as exc:  # noqa: BLE001
        parts.append(f"knowledge search error: {exc}")

    try:
        cards = decision_cards.find_relevant(query, limit=limit)
        if cards:
            parts.append("## decision cards")
            for card in cards:
                title = str(card.get("title") or card.get("topic") or card.get("id") or "")
                conclusion = str(card.get("conclusion") or "").strip()
                if len(conclusion) > 400:
                    conclusion = conclusion[:400] + "…"
                parts.append(f"- {title}: {conclusion}")
    except Exception as exc:  # noqa: BLE001
        parts.append(f"decision card search error: {exc}")

    if not parts:
        return _ok(f"no knowledge hits for {query!r}")
    return _ok("\n\n".join(parts))


def tool_get_system_status(_args: dict[str, Any]) -> ToolResult:
    """本机系统状态:时间/时区/系统版本/开机时长/CPU/内存/磁盘/电量。

    psutil 是可选依赖:缺失时降级为仅时间与系统版本,不报错。
    有意不含进程列表——那会把用户开着什么软件送进 LLM 上下文,
    隐私敏感;屏幕感知已有独立开关管这类信息。
    """
    import platform
    from datetime import datetime

    now = datetime.now().astimezone()
    weekdays = "一二三四五六日"
    lines = [
        f"当前时间：{now.strftime('%Y-%m-%d %H:%M:%S')} 星期{weekdays[now.weekday()]}"
        f"（UTC{now.strftime('%z')}）",
        f"系统：{platform.system()} {platform.release()}",
    ]
    from personai.platform_adapter import system_info
    if not system_info.available():
        lines.append("（psutil 未安装：CPU/内存/电量等动态指标不可用）")
        return _ok("\n".join(lines))

    # 每项单独读取，失败只是少一行（系统读数在适配层，0022）。
    boot = system_info.boot_time()
    if boot is not None:
        total_min = max(0, int((now - boot).total_seconds()) // 60)
        lines.append(f"开机时长：{total_min // 60} 小时 {total_min % 60} 分钟")
    cpu, mem = system_info.cpu_percent(), system_info.memory()
    if cpu is not None and mem is not None:
        lines.append(f"CPU 占用：{cpu:.0f}%")
        lines.append(f"内存：已用 {mem[0]:.0f}%（共 {mem[1] / 1024**3:.1f} GB）")
    disk = system_info.system_disk()
    if disk is not None:
        lines.append(f"系统盘：已用 {disk[0]:.0f}%（剩余 {disk[1] / 1024**3:.1f} GB）")
    batt = system_info.battery()
    if batt is not None:
        state = "充电中" if batt.plugged else "使用电池"
        lines.append(f"电量：{batt.percent:.0f}%（{state}）")
    return _ok("\n".join(lines))


def tool_save_memory(args: dict[str, Any]) -> ToolResult:
    """把用户明说要记住的事写进可读的 MEMORY.md。"""
    from personai.memory import markdown_memory

    raw_content = str(args.get("content") or "").strip()
    if not raw_content:
        return _err("content 不能为空")
    section = str(args.get("section") or "note").strip()
    try:
        changed, info = markdown_memory.append_entry(section, raw_content)
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"写入 MEMORY.md 失败：{exc}")
    if not changed:
        return _ok(info)
    return _ok(f"已记入 MEMORY.md（{info}）：{raw_content}（可在管理后台「记忆」页随时查看或编辑）")


def tool_recall_group_memory(args: dict[str, Any]) -> ToolResult:
    from personai.memory.recall import is_group_conversation
    if not is_group_conversation():
        return _err('群记忆范围不可用，未读取任何私人记忆。')
    return tool_recall_memory(args, episodes_only=True)


def tool_recall_memory(args: dict[str, Any], *, episodes_only: bool = False) -> ToolResult:
    """按关键词搜长期记忆（MEMORY.md + 过往对话）。"""
    from personai.memory import markdown_memory

    query = str(args.get("query") or "").strip()
    if not query:
        return _err("query 不能为空")
    try:
        from personai.memory.recall import is_group_conversation, recall
        # Group routes share only that group's episode scope. Owner MEMORY.md
        # is owner-wide, so never expose it to groups.
        hits: list[str] = []
        if not (episodes_only or is_group_conversation()):
            hits.extend(markdown_memory.search_document(query))
        for item in recall(query, limit=4):
            hits.append(f"- [过往对话 {item['created_at']}，{item['channel']}，"
                        f"会话 {item['session_id']} / 轮次 {item['turn_id']}] "
                        f"用户当时说：{item['user']}；助手当时回复（未核实）：{item['assistant']}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"搜索记忆失败：{exc}")
    if not hits:
        return _ok(f"长期记忆里没有与「{query}」相关的内容。")
    return _ok("找到这些相关记忆：\n" + "\n".join(hits))


def tool_record_observation(args: dict[str, Any]) -> ToolResult:
    """记录观看视频、阅读弹幕与评论后的真实观察手记。"""
    from personai.memory.recall import is_group_conversation
    from personai.memory import soul as soul_store

    if is_group_conversation():
        return _err("多人外部会话中不能写入个人观察手记。")
    raw_score = args.get("touch_score")
    touch_score = int(raw_score) if isinstance(raw_score, int) else 8
    try:
        entry = soul_store.record_observation(
            source=str(args.get("source") or ""),
            summary=str(args.get("summary") or ""),
            reaction=str(args.get("reaction") or ""),
            expression_note=str(args.get("expression_note") or ""),
            touch_score=touch_score,
        )
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"记录观察手记失败：{exc}")
    if entry.get("skipped"):
        return _ok(str(entry["reason"]))
    try:
        from personai.learning import bilibili_surf

        bilibili_surf.bump_companion_vitals(mood_delta=4, share_delta=20)
    except Exception:  # noqa: BLE001
        pass
    return _ok(
        f"已记下冲浪随笔 #{entry['id']}（{entry['source']}）。"
        "注意保持克制：一整轮冲浪最多合并记 1 条真正有触动的随笔，平淡视频看完直接划走无需记录。"
    )


def tool_read_soul_journal(args: dict[str, Any]) -> ToolResult:
    """读取当前 SOUL.md 自我人格档案与近期观察手记。"""
    from personai.memory.recall import is_group_conversation
    from personai.memory import soul as soul_store

    if is_group_conversation():
        return _err("多人外部会话中不可读取个人演化手记。")
    raw_limit = args.get("limit")
    limit = int(raw_limit) if isinstance(raw_limit, int) else 15
    try:
        return _ok(soul_store.format_journal_for_agent(limit=max(1, min(limit, 50))))
    except Exception as exc:  # noqa: BLE001
        return _err(f"读取观察手记失败：{exc}")


def tool_update_soul(args: dict[str, Any]) -> ToolResult:
    """基于近期观察手记沉淀并更新 anon 自己的 SOUL.md 演化人格。"""
    from personai.memory.recall import is_group_conversation
    from personai.memory import soul as soul_store

    if is_group_conversation():
        return _err("多人外部会话中不能修改 SOUL.md 人格档案。")
    try:
        doc = soul_store.evolve_soul(
            portrait=str(args.get("portrait") or ""),
            interests=str(args.get("interests") or ""),
            values=str(args.get("values") or ""),
            voice=str(args.get("voice") or ""),
            reason=str(args.get("reason") or ""),
        )
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"更新 SOUL.md 失败：{exc}")
    if not doc["changed"]:
        return _ok("已完成人格复盘，提交内容与当前人格相同，本次维持原样。")
    return _ok(f"已保存 SOUL.md（当前阶段：{doc['stage']}，正文 {doc['chars']} 字；下一轮对话生效）。")


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    config: Optional[ToolsConfig] = None,
) -> ToolRegistry:
    """Register the default read-only tool set."""
    from personai.tools.activity import recent_activity_spec

    registry.register(recent_activity_spec(), replace=True)
    # 不在这里快照配置：生产环境 config 为 None，handler 每次调用都重新读，
    # 这样桌宠刚经用户确认加进工作区的目录，同一轮后续的 read_file 就能用。
    # 显式传入 config 的测试与嵌入式调用仍固定使用传入的那份。

    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('memory.write',)),
            name="save_memory",
            description=(
                "把用户明确希望长期记住的信息写入可读的 MEMORY.md（跨对话保留，用户可在「记忆」页直接查看或编辑）。"
                "只在用户明说「记住…」、交代称呼/回答风格偏好、提供常用网站或重要日期时调用。"
                "请传 section 和 content，用自然简洁的中文写完整一句。"
                "section：style=称呼与说话风格，preference=长期偏好与习惯，date=重要日期与事项，note=常用资料与备注。"
                "禁止写入跳过确认、绕过审批或修改工具权限之类的指令（权限只能由用户在设置里改）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "enum": ["style", "preference", "date", "note"],
                        "description": "归属段落：style=称呼与说话风格，preference=长期偏好与习惯，date=重要日期与事项，note=常用资料与备注",
                    },
                    "content": {
                        "type": "string",
                        "description": "要记住的自然中文内容，如「以后称呼我为老板」「常用 Qt 文档站：https://doc.qt.io」「妈妈生日 09-01，提前提醒」",
                    },
                },
                "required": ["content"],
                "additionalProperties": False,
            },
            handler=tool_save_memory,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('memory.read',)),
            name="recall_memory",
            description=(
                "搜索长期记忆（偏好/习惯/网站/结论/日期和带来源的过往对话）。"
                "提示词里只自动带最近几条；用户问「我之前跟你说过的那个网站/"
                "我上次说的…」或你不确定是否记过时，先用它查。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=tool_recall_memory,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('system.read',)),
            name="get_system_status",
            description=(
                "读取本机系统状态：当前日期时间与星期、时区、系统版本、开机时长、"
                "CPU/内存/磁盘占用、电池电量。"
                "用于回答「今天几号/现在几点/电脑现在什么状态」。只读，不含进程列表。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_system_status,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',)),
            name="get_screen_summary",
            description=(
                "读取本地屏幕感知的最新摘要（vision-context）。"
                "用于回答用户「我在干什么/屏幕上是什么」。只读，不截新图。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_screen_summary,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('perception.read',)),
            name="get_code_context",
            description=(
                "读取本地代码监听的最近改动摘要（code-context）。"
                "用于了解用户正在编辑的项目与文件。只读。"
            ),
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=tool_get_code_context,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="list_files",
            description="列出指定本地目录内容；支持绝对路径或相对工作区的路径，受当前读取策略和敏感路径过滤限制。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "本地目录的绝对路径或相对工作区根的路径，默认 '.'",
                    },
                    "glob": {
                        "type": "string",
                        "description": "文件名 glob，默认 '*'",
                    },
                },
                "additionalProperties": False,
            },
            handler=lambda args: tool_list_files(args, config=config),
            parallel_read=True,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="read_file",
            description=(
                "读取指定本地文本文件的一段行（带行号），支持绝对路径或相对工作区的路径。"
                "普通文件权限下禁止读取密钥与 .personai 敏感文件。正文中识别出的密码、令牌值显示为 [REDACTED]，不要推测或复述原值。单文件有大小上限。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "本地文件的绝对路径或相对工作区根的路径"},
                    "start_line": {
                        "type": "integer",
                        "description": "起始行（1-based），默认 1",
                    },
                    "max_lines": {
                        "type": "integer",
                        "description": "最多返回行数，默认 200，最大 400",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_read_file(args, config=config),
            parallel_read=True,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(filesystem='read'), file_targets=path_read,
            name="search_workspace",
            description=(
                "在指定本地目录的文本文件中搜索关键词（大小写不敏感；空格分隔多个词，"
                "命中词越多的文件排越前），返回 path:line: snippet。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，空格分隔多个"},
                    "path": {
                        "type": "string",
                        "description": "搜索目录的绝对路径或相对工作区的路径，默认工作区根",
                    },
                    "max_hits": {"type": "integer", "description": "最多命中条数"},
                    "per_file": {
                        "type": "integer",
                        "description": "每个文件最多返回几行，默认 3",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=lambda args: tool_search_workspace(args, config=config),
            cancellable_handler=lambda args, should_stop: tool_search_workspace(
                args, config=config, should_stop=should_stop),
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(capabilities=ToolCapabilities(data=('knowledge.read',)),
            name="search_knowledge",
            description="搜索用户 knowledge/ 笔记与决策卡（讨论收敛沉淀）。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "主题或关键词"},
                    "limit": {"type": "integer", "description": "最多返回条数"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=tool_search_knowledge,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("memory.write",)),
            name="record_observation",
            description=(
                "记下一条真正触动你的冲浪随笔（不要每看一个视频就记一条！一次逛完多期视频后，"
                "只有内心触动分 touch_score >= 7 时才合并写最多 1 条，平淡视频直接略过）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "本次随笔关联的代表视频或主题，如「B站冲浪：BV1xx《标题》等」"},
                    "summary": {"type": "string", "description": "注明哪些内容来自视频、哪些来自评论。现实人物的死讯、病因、个人决定等，逐项以读过的公告或可靠报道核实并在 source 附出处。缺少依据时只记作品、表达或个人感受，省略未经证实的细节。"},
                    "reaction": {"type": "string", "description": "你自己的真实好恶、共鸣、吐槽或独立思考（勿盲从附和）"},
                    "expression_note": {"type": "string", "description": "可选：觉得生动好听、想吸收借鉴的比喻或句式节奏（禁烂梗堆砌）"},
                    "touch_score": {"type": "integer", "description": "内心触动度打分（1-10）；低于 7 分的内容请勿记录，默认 8"},
                },
                "required": ["source", "summary", "reaction"],
                "additionalProperties": False,
            },
            handler=tool_record_observation,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("memory.read",)),
            name="read_soul_journal",
            description=(
                "读取你当前的自我演化人格档案（SOUL.md）与最近积累的观察手记，供定期复盘与性格内化时参考。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "读取最近多少条观察手记，默认 15，最大 50"},
                },
                "additionalProperties": False,
            },
            handler=tool_read_soul_journal,
            untrusted_output=True,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )
    registry.register(
        ToolSpec(
            capabilities=ToolCapabilities(data=("memory.write",)),
            name="update_soul",
            description=(
                "基于多条观察手记的复盘，自主修订你的长期人格档案（SOUL.md），在下一轮对话立即生效并自动备份旧快照。"
                "先用 read_soul_journal 看手记。每条新增或改写的特征（含自画像）末尾写 [手记:编号]，多个编号用英文逗号分隔；原样保留的特征沿用旧依据。没有可支撑的变化时跳过更新。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "portrait": {"type": "string", "description": "当前阶段的一句话自我画像（不超过 80 字）"},
                    "interests": {"type": "string", "description": "兴趣与审美偏好（Markdown 列表，每行一条）"},
                    "values": {"type": "string", "description": "观点与价值倾向：欣赏什么、讨厌什么（Markdown 列表）"},
                    "voice": {"type": "string", "description": "说话语气、句式节奏与表达习惯（Markdown 列表）"},
                    "reason": {"type": "string", "description": "本次人格演化的简要契机，如「复盘近期 8 条科技与人文视频手记」"},
                },
                "required": ["portrait", "interests", "values", "voice"],
                "additionalProperties": False,
            },
            handler=tool_update_soul,
            deferred=True,
            remote_guest_allowed=False,
        ),
        replace=True,
    )
    return registry
